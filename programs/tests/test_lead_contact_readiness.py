from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase

from organizations.models import Organization, UserOrganizationMembership
from programs.models import Adult
from programs.utils.notifications import get_local_lead_mentor_notification_emails


class LeadContactReadinessTests(TestCase):
    def setUp(self):
        self.alpha = Organization.objects.create(name="Alpha", subdomain="report-alpha")
        self.beta = Organization.objects.create(name="Beta", subdomain="report-beta")

    def lead(self, name, organization, *, profile_org=None, personal="", org_email=""):
        user = get_user_model().objects.create_user(
            username=name, email=f"{name}@login.example.test"
        )
        UserOrganizationMembership.objects.create(
            user=user, organization=organization, role="LeadMentor"
        )
        if profile_org is not None:
            Adult.objects.create(
                user=user,
                organization=profile_org,
                legal_first_name="Test",
                last_name="Person",
                personal_email=personal,
                org_email=org_email,
            )
        return user

    def report(self, *args):
        output = StringIO()
        call_command("report_lead_contact_readiness", *args, stdout=output)
        return output.getvalue()

    def test_findings_use_same_contact_policy_and_show_no_sensitive_addresses(self):
        missing = self.lead("missing", self.alpha)
        foreign = self.lead("foreign", self.alpha, profile_org=self.beta)
        blank = self.lead("blank", self.alpha, profile_org=self.alpha)
        invalid = self.lead(
            "invalid",
            self.alpha,
            profile_org=self.alpha,
            personal="bad-address",
            org_email="unused@example.test",
        )
        valid = self.lead(
            "valid", self.alpha, profile_org=self.alpha, org_email="valid@example.test"
        )
        self.lead("beta", self.beta)
        queries = []

        def capture_sql(execute, sql, params, many, context):
            queries.append(sql)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(capture_sql):
            output = self.report("--organization", self.alpha.subdomain)
        for user in (missing, foreign):
            self.assertIn(
                f"NO_LOCAL_PROFILE organization={self.alpha.pk} user={user.pk}", output
            )
        self.assertIn(
            f"NO_CONTACT organization={self.alpha.pk} user={blank.pk}", output
        )
        self.assertIn(
            f"INVALID_CONTACT organization={self.alpha.pk} user={invalid.pk}", output
        )
        self.assertNotIn(f"user={valid.pk}", output)
        self.assertNotIn(f"organization={self.beta.pk}", output)
        self.assertNotIn("@example.test", output)
        self.assertNotIn("bad-address", output)
        self.assertTrue(queries)
        for sql in queries:
            self.assertRegex(sql, r"(?i)^\s*SELECT\b")
        self.assertNotIn(f"NO_USABLE_CONTACT organization={self.alpha.pk}", output)

    def test_organizations_without_usable_leads_are_reported(self):
        lead = self.lead("missing", self.alpha)
        self.lead(
            "inactive", self.beta, profile_org=self.beta, personal="valid@example.test"
        )
        UserOrganizationMembership.objects.filter(organization=self.beta).update(
            is_active=False
        )
        output = self.report()
        self.assertIn(
            f"NO_LOCAL_PROFILE organization={self.alpha.pk} user={lead.pk}", output
        )
        self.assertIn(f"NO_USABLE_CONTACT organization={self.alpha.pk}", output)
        self.assertIn(f"NO_USABLE_CONTACT organization={self.beta.pk}", output)

    def test_unknown_organization_is_an_error(self):
        for subdomain in ("missing-org", ""):
            with self.subTest(subdomain=subdomain), self.assertRaises(CommandError):
                self.report("--organization", subdomain)

    def test_inactive_accounts_and_nonlead_roles_are_excluded(self):
        inactive = self.lead(
            "inactive", self.alpha, profile_org=self.alpha, personal="a@example.test"
        )
        inactive.is_active = False
        inactive.save(update_fields=["is_active"])
        mentor = self.lead(
            "mentor", self.alpha, profile_org=self.alpha, personal="b@example.test"
        )
        UserOrganizationMembership.objects.filter(user=mentor).update(role="Mentor")
        output = self.report("--organization", self.alpha.subdomain)
        self.assertIn(f"NO_USABLE_CONTACT organization={self.alpha.pk}", output)
        self.assertNotIn(f"user={inactive.pk}", output)
        self.assertNotIn(f"user={mentor.pk}", output)

    def test_report_does_not_query_per_lead(self):
        for n in range(5):
            self.lead(
                f"lead{n}",
                self.alpha,
                profile_org=self.alpha,
                personal=f"lead{n}@example.test",
            )
        with self.assertNumQueries(3):
            output = self.report("--organization", self.alpha.subdomain)
        self.assertIn("Findings: 0", output)

    def test_report_and_sender_share_contact_assessment(self):
        lead = self.lead(
            "shared-rule", self.alpha, profile_org=self.alpha, personal="a@example.test"
        )
        with patch(
            "programs.utils.contact_email.assess_lead_mentor_contact",
            return_value=(None, "NO_CONTACT"),
        ) as assessment:
            output = self.report("--organization", self.alpha.subdomain)
            with self.assertLogs("programs.utils.notifications", level="WARNING"):
                recipients = get_local_lead_mentor_notification_emails(self.alpha)
        self.assertIn(f"NO_CONTACT organization={self.alpha.pk} user={lead.pk}", output)
        self.assertIn(f"NO_USABLE_CONTACT organization={self.alpha.pk}", output)
        self.assertEqual(recipients, [])
        self.assertEqual(assessment.call_count, 2)
