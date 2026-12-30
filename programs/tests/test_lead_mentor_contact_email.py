from django.contrib.auth import get_user_model
from django.test import TestCase

from organizations.models import Organization, UserOrganizationMembership
from programs.models import Adult
from programs.utils.notifications import get_local_lead_mentor_notification_emails


class LeadMentorContactEmailTests(TestCase):
    def setUp(self):
        self.alpha = Organization.objects.create(
            name="Alpha", subdomain="lead-contact-alpha"
        )
        self.beta = Organization.objects.create(
            name="Beta", subdomain="lead-contact-beta"
        )

    def lead(self, username, *, profile_org=None, personal="", org_email=""):
        user = get_user_model().objects.create_user(
            username=username, email=f"{username}@login.example.test"
        )
        UserOrganizationMembership.objects.create(
            user=user, organization=self.alpha, role="LeadMentor"
        )
        if profile_org is not None:
            Adult.objects.create(
                organization=profile_org,
                user=user,
                legal_first_name="Test",
                last_name="Lead",
                personal_email=personal,
                org_email=org_email,
            )
        return user

    def test_only_local_profile_contacts_are_used_and_deduplicated(self):
        self.lead(
            "personal",
            profile_org=self.alpha,
            personal=" Personal@example.test ",
            org_email="unused@example.test",
        )
        self.lead("duplicate", profile_org=self.alpha, personal="personal@EXAMPLE.test")
        self.lead("org", profile_org=self.alpha, org_email="org@example.test")
        self.lead("none")
        self.lead("blank", profile_org=self.alpha)
        self.lead("foreign", profile_org=self.beta, personal="foreign@example.test")
        self.lead(
            "invalid",
            profile_org=self.alpha,
            personal="invalid",
            org_email="not-a-fallback@example.test",
        )

        with self.assertLogs("programs.utils.notifications", level="WARNING") as logs:
            addresses = get_local_lead_mentor_notification_emails(self.alpha)
        self.assertEqual(addresses, ["Personal@example.test", "org@example.test"])
        self.assertNotIn("@login.example.test", " ".join(logs.output))
        self.assertNotIn("foreign@example.test", " ".join(logs.output))

    def test_inactive_or_nonlead_members_are_not_recipients(self):
        inactive_user = self.lead(
            "inactive-user", profile_org=self.alpha, personal="inactive@example.test"
        )
        inactive_user.is_active = False
        inactive_user.save(update_fields=["is_active"])
        inactive_membership = self.lead(
            "inactive-membership",
            profile_org=self.alpha,
            personal="inactive-membership@example.test",
        )
        UserOrganizationMembership.objects.filter(user=inactive_membership).update(
            is_active=False
        )
        mentor = self.lead(
            "mentor", profile_org=self.alpha, personal="mentor@example.test"
        )
        UserOrganizationMembership.objects.filter(user=mentor).update(role="Mentor")
        self.assertEqual(get_local_lead_mentor_notification_emails(self.alpha), [])

    def test_contacts_are_loaded_without_per_member_queries(self):
        for index in range(4):
            self.lead(
                f"lead{index}",
                profile_org=self.alpha,
                personal=f"contact{index}@example.test",
            )
        with self.assertNumQueries(1):
            addresses = get_local_lead_mentor_notification_emails(self.alpha)
        self.assertEqual(len(addresses), 4)
