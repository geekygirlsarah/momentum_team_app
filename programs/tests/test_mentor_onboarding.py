from datetime import date

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from applications.models import Application
from momentum.tests.scoped_auth import scoped_login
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
        self.organization = Organization.objects.get(subdomain="gos")
        self.other_organization = Organization.objects.create(
            name="Other Organization", subdomain="other"
        )
        for organization in (self.organization, self.other_organization):
            organization_settings = dict(organization.settings or {})
            organization_settings.update(
                org_account_enabled=True, org_email_domain="example.test"
            )
            organization.settings = organization_settings
            organization.save(update_fields=["settings"])
        BackgroundCheckType.objects.filter(organization=self.organization).update(
            is_active=False
        )
        self.lead = User.objects.create_user(
            username="onboarding-lead", email="lead@example.test"
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.lead, organization=self.organization, role="LeadMentor"
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.lead, organization=self.other_organization, role="LeadMentor"
        )
        self.mentor_user = User.objects.create_user(
            username="onboarding-mentor", email="mentor@example.test"
        )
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
            username="other-onboarding-mentor", email="other-mentor@example.test"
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
        self.other_lead = User.objects.create_user(
            username="other-onboarding-lead", email="other-lead@example.test"
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.other_lead,
            organization=self.other_organization,
            role="LeadMentor",
        )
        self._login_as(self.lead, self.organization, "gos.localhost")

    def _login_as(self, user, organization, host):
        scoped_login(
            self.client,
            user,
            organization=organization,
            host=host,
            login_email=user.email,
        )

    def test_lead_can_open_mentor_onboarding_overview(self):
        response = self.client.get(
            reverse("mentor_onboarding_overview"), HTTP_HOST="gos.localhost"
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Mentor Onboarding")
        self.assertContains(response, reverse("mentor_onboarding_overview"))

    def test_overview_groups_pending_required_and_optional_mentor_steps(self):
        required_step = self.create_step()
        optional_step = self.create_step(
            title="Create a CAD account", display_order=2, is_required=False
        )
        second_user = get_user_model().objects.create_user(
            username="second-onboarding-mentor"
        )
        UserOrganizationMembership.objects.create(
            user=second_user, organization=self.organization, role="Mentor"
        )
        second_mentor = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Bea",
            last_name="Mentor",
            is_mentor=True,
            user=second_user,
        )
        self.client.post(
            reverse("mentor_onboarding_application_approval", args=[self.mentor.pk]),
            {"confirmed": "true"},
        )
        self.client.post(
            reverse(
                "mentor_onboarding_step",
                kwargs={"pk": self.mentor.pk, "step_pk": required_step.pk},
            ),
            {"completed": "true"},
        )

        response = self.client.get(reverse("mentor_onboarding_overview"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["mentors_needing_required_steps"], 1)
        items = {item["key"]: item for item in response.context["onboarding_items"]}
        required_item = items[f"custom_{required_step.pk}"]
        optional_item = items[f"custom_{optional_step.pk}"]
        self.assertEqual(items["application_approved"]["number"], 1)
        self.assertEqual(required_item["number"], 2)
        self.assertEqual(optional_item["number"], 3)
        self.assertEqual(
            [mentor.pk for mentor in required_item["pending_mentors"]],
            [second_mentor.pk],
        )
        self.assertFalse(optional_item["is_required"])
        self.assertEqual(
            {mentor.pk for mentor in optional_item["pending_mentors"]},
            {self.mentor.pk, second_mentor.pk},
        )
        self.assertContains(response, "Create a CAD account")
        self.assertContains(response, "Optional")
        self.assertNotContains(response, "Grace Hopper")

        profile = self.client.get(reverse("adult_detail", args=[self.mentor.pk]))
        self.assertEqual(profile.context["adult"].onboarding_total, 2)
        self.assertEqual(profile.context["adult"].onboarding_completed, 2)

    def test_only_leads_can_view_overview_and_data_is_organization_scoped(self):
        self._login_as(self.mentor_user, self.organization, "gos.localhost")
        response = self.client.get(reverse("mentor_onboarding_overview"))
        self.assert_denied(response)

        self._login_as(self.other_lead, self.other_organization, "other.localhost")
        response = self.client.get(
            reverse("mentor_onboarding_overview"), HTTP_HOST="other.localhost"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Grace Hopper")
        self.assertNotContains(response, "Ada Lovelace")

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

    def step_update_payload(self, steps):
        payload = {"action": "update_steps", "step_ids": []}
        for step in steps:
            prefix = f"step-{step.pk}"
            payload["step_ids"].append(str(step.pk))
            payload[f"{prefix}-title"] = step.title
            payload[f"{prefix}-description"] = step.description
            if step.is_required:
                payload[f"{prefix}-is_required"] = "on"
            if step.mentor_can_complete:
                payload[f"{prefix}-mentor_can_complete"] = "on"
            if step.is_active:
                payload[f"{prefix}-is_active"] = "on"
        return payload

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
        self.assertContains(profile, "1. Application approved")
        self.assertContains(profile, "2. Read the mentor handbook")
        self.assertContains(profile, "Read the mentor handbook")
        self.assertEqual(profile.context["adult"].onboarding_total, 2)
        self.assertEqual(profile.context["adult"].onboarding_completed, 0)
        self.assertContains(profile, 'role="progressbar"')
        self.assertContains(profile, 'aria-valuenow="0"')

        roster = self.client.get(reverse("mentor_list"))
        self.assertEqual(roster.status_code, 200)
        self.assertContains(roster, "0 of 2 required complete")
        self.assertContains(roster, reverse("adult_detail", args=[self.mentor.pk]))
        self.assertContains(roster, "Onboarding")
        self.assertContains(
            roster,
            'aria-label="Incomplete: 0 of 2 required onboarding steps"',
            count=2,
        )
        self.assertContains(roster, "bi-exclamation-circle-fill", count=2)
        self.assertContains(roster, 'role="progressbar"', count=2)
        self.assertContains(roster, 'aria-valuenow="0"', count=2)

    def test_onboarding_progress_bar_updates_for_partial_and_complete_progress(self):
        first_step = self.create_step()
        second_step = self.create_step(
            title="Create an organization email", display_order=2
        )
        self.client.post(
            reverse("mentor_onboarding_application_approval", args=[self.mentor.pk]),
            {"confirmed": "true"},
        )
        self.client.post(
            reverse(
                "mentor_onboarding_step",
                kwargs={"pk": self.mentor.pk, "step_pk": first_step.pk},
            ),
            {"completed": "true"},
        )

        profile = self.client.get(reverse("adult_detail", args=[self.mentor.pk]))
        roster = self.client.get(reverse("mentor_list"))
        self.assertContains(profile, 'aria-valuenow="66"')
        self.assertContains(profile, 'aria-valuetext="2 of 3 required steps complete"')
        self.assertContains(profile, 'style="width: 66%"')
        self.assertContains(roster, 'aria-valuenow="66"', count=1)

        self.client.post(
            reverse(
                "mentor_onboarding_step",
                kwargs={"pk": self.mentor.pk, "step_pk": second_step.pk},
            ),
            {"completed": "true"},
        )
        profile = self.client.get(reverse("adult_detail", args=[self.mentor.pk]))
        roster = self.client.get(reverse("mentor_list"))
        self.assertContains(profile, 'aria-valuenow="100"')
        self.assertContains(roster, 'aria-valuenow="100"', count=1)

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

        self.assertContains(roster, "2 of 2 required complete")
        self.assertContains(
            roster, 'aria-label="Complete: 2 of 2 required onboarding steps"'
        )
        self.assertContains(roster, "bi-check-circle-fill")
        self.assertContains(roster, 'aria-valuenow="100"')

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

        self._login_as(self.mentor_user, self.organization, "gos.localhost")
        roster = self.client.get(reverse("mentor_list"))

        self.assertEqual(roster.status_code, 200)
        self.assertContains(roster, "0 of 3 required complete", count=1)
        self.assertContains(roster, 'role="progressbar"', count=1)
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
            username="outside-onboarding-lead", email="outside-lead@example.test"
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

        self._login_as(outside_lead, self.organization, "gos.localhost")
        roster = self.client.get(reverse("mentor_list"), HTTP_HOST="gos.localhost")

        self.assertEqual(roster.status_code, 200)
        self.assertNotContains(roster, "0 of 2 required complete")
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

    def test_checklists_number_applicable_builtin_steps_before_custom_steps(self):
        BackgroundCheckType.objects.create(
            organization=self.organization,
            name="Mentor clearance",
            applies_to_mentors=True,
        )
        MentorAgreement.objects.create(
            organization=self.organization,
            slug="mentor-code-of-conduct",
            version=1,
            title="Mentor code of conduct",
            effective_date=date.today(),
            is_active=True,
        )
        self.create_step(title="Complete orientation")
        expected_titles = [
            "Application approved",
            "Background clearances",
            "Organization agreements",
            "Complete orientation",
        ]

        profile = self.client.get(reverse("adult_detail", args=[self.mentor.pk]))
        profile_steps = profile.context["adult"].onboarding_steps
        self.assertEqual(
            [(step["number"], step["title"]) for step in profile_steps],
            list(enumerate(expected_titles, start=1)),
        )

        overview = self.client.get(reverse("mentor_onboarding_overview"))
        overview_items = overview.context["onboarding_items"]
        self.assertEqual(
            [(item["number"], item["title"]) for item in overview_items],
            list(enumerate(expected_titles, start=1)),
        )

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
        self._login_as(self.mentor_user, self.organization, "gos.localhost")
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

        self._login_as(self.mentor_user, self.organization, "gos.localhost")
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
                "is_required": "on",
                "mentor_can_complete": "on",
                "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        step = MentorOnboardingStep.objects.get(title="Get an organization email")
        self.assertEqual(step.organization, self.organization)
        self.assertTrue(step.is_required)

        response = self.client.post(
            reverse("portal_onboarding_steps"),
            {
                "action": "add_step",
                "title": "Create a CAD account",
                "description": "Request a CAD account if needed.",
                "is_required": "false",
                "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        optional_step = MentorOnboardingStep.objects.get(title="Create a CAD account")
        self.assertFalse(optional_step.is_required)
        step.refresh_from_db()
        self.assertEqual(step.display_order, 0)
        self.assertEqual(optional_step.display_order, 1)

        self._login_as(self.other_lead, self.other_organization, "other.localhost")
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

    def test_lead_can_update_multiple_onboarding_steps_with_one_submission(self):
        first_step = self.create_step()
        second_step = self.create_step(
            title="Create an organization email",
            display_order=2,
            mentor_can_complete=False,
        )
        payload = self.step_update_payload([first_step, second_step])
        payload.update(
            {
                f"step-{first_step.pk}-title": "Read the updated handbook",
                f"step-{first_step.pk}-description": "Read the new handbook.",
                f"step-{second_step.pk}-title": "Set up the organization email",
                f"step-{second_step.pk}-mentor_can_complete": "on",
                f"step-{second_step.pk}-is_active": "on",
            }
        )
        payload.pop(f"step-{second_step.pk}-is_required")
        payload.pop(f"step-{first_step.pk}-is_active")

        response = self.client.post(reverse("portal_onboarding_steps"), payload)

        self.assertEqual(response.status_code, 302)
        first_step.refresh_from_db()
        second_step.refresh_from_db()
        self.assertEqual(first_step.title, "Read the updated handbook")
        self.assertEqual(first_step.description, "Read the new handbook.")
        self.assertEqual(first_step.display_order, 0)
        self.assertFalse(first_step.is_active)
        self.assertEqual(second_step.title, "Set up the organization email")
        self.assertEqual(second_step.display_order, 1)
        self.assertFalse(second_step.is_required)
        self.assertTrue(second_step.mentor_can_complete)
        self.assertTrue(second_step.is_active)

    def test_invalid_step_edit_does_not_partially_save_and_redisplays_errors(self):
        first_step = self.create_step()
        second_step = self.create_step(
            title="Create an organization email", display_order=2
        )
        payload = self.step_update_payload([first_step, second_step])
        payload[f"step-{first_step.pk}-title"] = "   "
        payload[f"step-{second_step.pk}-title"] = "Updated email setup"

        response = self.client.post(reverse("portal_onboarding_steps"), payload)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This field is required.")
        self.assertContains(response, "Updated email setup")
        first_step.refresh_from_db()
        second_step.refresh_from_db()
        self.assertEqual(first_step.title, "Read the mentor handbook")
        self.assertEqual(second_step.title, "Create an organization email")

    def test_batch_step_edit_rejects_duplicate_and_foreign_step_ids(self):
        local_step = self.create_step()
        foreign_step = self.create_step(
            organization=self.other_organization,
            title="Foreign onboarding step",
        )
        payload = self.step_update_payload([local_step])
        payload["step_ids"].append(str(foreign_step.pk))
        payload[f"step-{local_step.pk}-title"] = "Should not be saved"

        response = self.client.post(reverse("portal_onboarding_steps"), payload)

        self.assert_denied(response)
        local_step.refresh_from_db()
        self.assertEqual(local_step.title, "Read the mentor handbook")

        payload["step_ids"] = [str(local_step.pk), str(local_step.pk)]
        response = self.client.post(reverse("portal_onboarding_steps"), payload)

        self.assert_denied(response)
        local_step.refresh_from_db()
        self.assertEqual(local_step.title, "Read the mentor handbook")

    def test_only_leads_can_submit_batch_step_edits(self):
        step = self.create_step()
        payload = self.step_update_payload([step])
        payload[f"step-{step.pk}-title"] = "Should not be saved"
        self._login_as(self.mentor_user, self.organization, "gos.localhost")

        response = self.client.post(reverse("portal_onboarding_steps"), payload)

        self.assert_denied(response)
        step.refresh_from_db()
        self.assertEqual(step.title, "Read the mentor handbook")

    def test_settings_page_has_one_save_button_for_existing_steps(self):
        self.create_step()
        response = self.client.get(reverse("portal_settings"), {"tab": "onboarding"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Save onboarding steps")
        self.assertNotContains(response, "Save step")

    def test_settings_page_shows_fixed_builtin_steps_before_custom_steps(self):
        first_step = self.create_step(title="First setup", display_order=10)
        second_step = self.create_step(title="Second setup", display_order=20)

        response = self.client.get(reverse("portal_settings"), {"tab": "onboarding"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-mentor-onboarding-built-in-step", count=3)
        content = response.content.decode()
        built_in_titles = [
            "1. Application approved",
            "2. Background clearances",
            "3. Organization agreements",
        ]
        for title in built_in_titles:
            self.assertIn(title, content)
        self.assertLess(
            content.index("1. Application approved"),
            content.index("2. Background clearances"),
        )
        self.assertLess(
            content.index("2. Background clearances"),
            content.index("3. Organization agreements"),
        )
        self.assertContains(response, "<span data-onboarding-step-number>4.</span>")
        self.assertContains(response, "<span data-onboarding-step-number>5.</span>")
        self.assertLess(
            content.index('value="First setup"'),
            content.index('value="Second setup"'),
        )
        self.assertNotContains(response, f'id="step-{first_step.pk}-display_order"')
        self.assertNotContains(response, f'id="step-{second_step.pk}-display_order"')
        self.assertContains(response, 'data-onboarding-move="up"', count=2)
        self.assertContains(response, 'data-onboarding-move="down"', count=2)

    def test_settings_steps_can_be_reordered_and_saved(self):
        first_step = self.create_step(title="First setup", display_order=10)
        second_step = self.create_step(title="Second setup", display_order=20)
        response = self.client.get(reverse("portal_settings"), {"tab": "onboarding"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-onboarding-move="up"', count=2)
        self.assertContains(response, 'data-onboarding-move="down"', count=2)
        self.assertContains(response, "mentor_onboarding_order.js")
        content = response.content.decode()
        self.assertLess(
            content.index('value="First setup"'),
            content.index('value="Second setup"'),
        )

        payload = self.step_update_payload([second_step, first_step])
        update_response = self.client.post(reverse("portal_onboarding_steps"), payload)

        self.assertEqual(update_response.status_code, 302)
        second_step.refresh_from_db()
        first_step.refresh_from_db()
        self.assertEqual(second_step.display_order, 0)
        self.assertEqual(first_step.display_order, 1)
        response = self.client.get(reverse("portal_settings"), {"tab": "onboarding"})
        content = response.content.decode()
        self.assertLess(
            content.index('value="Second setup"'),
            content.index('value="First setup"'),
        )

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
