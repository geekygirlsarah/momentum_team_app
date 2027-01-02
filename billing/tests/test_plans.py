from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from billing.models import (
    BillingPlanVersion,
    BillingTier,
    OrganizationPlanAssignment,
    StudentMonthCount,
)
from billing.pricing import estimate
from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import Enrollment, Program, Student

TIERS = (("Small", 30, "30.00"), ("Medium", 75, "50.00"), ("Large", 150, "80.00"))
JANUARY = date(2027, 1, 1)


def make_plan(name="2027 pricing", publish=True, **kwargs):
    plan = BillingPlanVersion.objects.create(name=name, **kwargs)
    for tier_name, limit, price in TIERS:
        BillingTier.objects.create(
            version=plan,
            name=tier_name,
            student_limit=limit,
            monthly_price=Decimal(price),
        )
    if publish:
        plan.status = BillingPlanVersion.Status.PUBLISHED
        plan.save()
    return plan


class PricingTests(TestCase):
    def test_tier_boundaries_include_less_than_ten_percent_over(self):
        plan = make_plan()
        for count, price in (
            (0, "30.00"),
            (32, "30.00"),
            (33, "50.00"),
            (82, "50.00"),
            (83, "80.00"),
            (164, "80.00"),
            (165, None),
        ):
            with self.subTest(count=count):
                amount = estimate(plan, count)["amount"]
                self.assertEqual(amount, price and Decimal(price))

    def test_published_tiers_cannot_be_changed(self):
        tier = make_plan().tiers.first()
        tier.monthly_price = Decimal("1.00")

        with self.assertRaises(ValidationError):
            tier.save()
        with self.assertRaises(ValidationError):
            tier.delete()


class BillingViewTestCase(TestCase):
    def setUp(self):
        now = datetime(2027, 1, 15, 17, tzinfo=timezone.utc)
        patcher = patch("django.utils.timezone.now", lambda: now)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.org = Organization.objects.create(name="Bill Org", subdomain="bill-org")
        self.other = Organization.objects.create(name="Other", subdomain="other-org")

    def member(self, role, organization=None):
        organization = organization or self.org
        user = get_user_model().objects.create_user(
            username=f"{role}-{organization.subdomain}"
        )
        UserOrganizationMembership.objects.create(
            user=user, organization=organization, role=role
        )
        scoped_login(self.client, user, organization=organization)
        return user

    def enroll(self, organization, first_name):
        program, _ = Program.objects.get_or_create(
            organization=organization, name=f"{organization.name} robotics"
        )
        student = Student.objects.create(
            organization=organization,
            legal_first_name=first_name,
            last_name="Example",
        )
        Enrollment.objects.create(
            student=student, program=program, organization=organization
        )
        return student


class TeamBillingPageTests(BillingViewTestCase):
    def assertNotFound(self, response):
        # The project's 404 handler redirects home with a message.
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    def assign(self, organization=None, plan=None, month=JANUARY):
        return OrganizationPlanAssignment.objects.create(
            organization=organization or self.org,
            version=plan or make_plan(),
            start_month=month,
        )

    def test_page_and_menu_link_show_without_a_plan(self):
        self.member("LeadMentor")
        url = reverse("billing:overview")

        self.assertContains(self.client.get(url), "No billing plan at the moment")
        self.assertContains(
            self.client.get(reverse("portal_settings")), f'href="{url}"'
        )
        self.assertNotFound(self.client.get(reverse("billing:print")))

    def test_other_roles_are_denied(self):
        self.assign()
        for role in ("Mentor", "Parent", "Student"):
            with self.subTest(role=role):
                self.member(role)
                for name in ("billing:overview", "billing:print"):
                    self.assertEqual(self.client.get(reverse(name)).status_code, 302)

    def test_anonymous_users_are_sent_to_log_in(self):
        self.assign()
        response = self.client.get(reverse("billing:overview"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])

    def test_lead_mentor_sees_only_their_own_students(self):
        self.assign()
        self.enroll(self.org, "Mine")
        self.enroll(self.other, "Theirs")
        self.member("LeadMentor")

        response = self.client.get(reverse("billing:overview"))

        self.assertContains(response, "Mine Example")
        self.assertNotContains(response, "Theirs")
        self.assertContains(response, "you are not being charged")
        self.assertEqual(response.context["estimate"]["count"], 1)
        self.assertEqual(response.context["estimate"]["amount"], Decimal("30.00"))
        printed = self.client.get(reverse("billing:print"))
        self.assertContains(printed, "not an invoice")
        self.assertNotContains(printed, "Mine Example")

    def test_counting_rule_and_removed_students(self):
        StudentMonthCount.objects.create(
            organization=self.org, month=JANUARY, student_id=999999
        )
        assignment = self.assign()
        self.member("LeadMentor")
        url = reverse("billing:overview")

        self.assertEqual(self.client.get(url).context["estimate"]["count"], 0)

        assignment.version = make_plan(
            "Any", counting_rule=BillingPlanVersion.CountingRule.ANY_ENROLLMENT
        )
        assignment.save()
        response = self.client.get(url)

        self.assertEqual(response.context["estimate"]["count"], 1)
        self.assertContains(response, "Removed student")

    def test_unknown_month_is_not_found(self):
        self.assign()
        self.member("LeadMentor")

        for value in ("2020-01", "nonsense"):
            response = self.client.get(reverse("billing:overview"), {"month": value})
            self.assertNotFound(response)


class PlatformPlanTests(BillingViewTestCase):
    def login_superuser(self):
        user = get_user_model().objects.create_superuser(
            username="root", email="root@example.test", password=None
        )
        scoped_login(self.client, user, platform=True)

    def plan_data(self, name="Mine", price="30"):
        data = {
            "name": name,
            "counting_rule": "running_program",
            "grace_percent": "10",
            "tiers-TOTAL_FORMS": "1",
            "tiers-INITIAL_FORMS": "0",
            "tiers-0-name": "Small",
            "tiers-0-student_limit": "30",
            "tiers-0-monthly_price": price,
        }
        return data

    def action(self, plan, action):
        return self.client.post(
            reverse("platform_admin:billing_plan_action", args=[plan.pk, action])
        )

    def test_create_publish_copy_and_lock(self):
        self.login_superuser()
        self.client.post(
            reverse("platform_admin:billing_plan_create"), self.plan_data()
        )
        plan = BillingPlanVersion.objects.get()
        self.action(plan, "publish")

        edit = reverse("platform_admin:billing_plan_edit", args=[plan.pk])
        self.assertEqual(self.client.get(edit).status_code, 302)
        self.action(plan, "copy")
        copy = BillingPlanVersion.objects.exclude(pk=plan.pk).get()
        self.assertTrue(copy.is_draft)
        self.assertEqual(copy.tiers.get().monthly_price, Decimal("30.00"))
        self.assertContains(
            self.client.get(reverse("platform_admin:billing_plans")), "0&ndash;32"
        )

    def test_invalid_tiers_are_rejected(self):
        self.login_superuser()
        data = self.plan_data()
        data.update(
            {
                "tiers-TOTAL_FORMS": "2",
                "tiers-1-name": "Big",
                "tiers-1-student_limit": "75",
                "tiers-1-monthly_price": "10",
            }
        )

        response = self.client.post(reverse("platform_admin:billing_plan_create"), data)

        self.assertContains(response, "A larger tier cannot cost less.")
        self.assertFalse(BillingPlanVersion.objects.exists())

    def test_assignment_keeps_past_months(self):
        self.login_superuser()
        plan = make_plan()
        draft = make_plan("Draft", publish=False)
        assign = reverse("platform_admin:billing_plan_assign", args=[self.org.pk])

        for data in (
            {"version": draft.pk, "start_month": "2027-01"},
            {"version": plan.pk, "start_month": "2026-12"},
        ):
            self.client.post(assign, data)
        self.assertFalse(OrganizationPlanAssignment.objects.exists())

        self.client.post(assign, {"version": plan.pk, "start_month": "2027-01"})
        current = OrganizationPlanAssignment.objects.get()
        past = OrganizationPlanAssignment.objects.create(
            organization=self.org, version=plan, start_month=date(2026, 12, 1)
        )
        for assignment in (current, past):
            self.client.post(
                reverse(
                    "platform_admin:billing_plan_unassign",
                    args=[self.org.pk, assignment.pk],
                )
            )

        self.assertEqual(list(OrganizationPlanAssignment.objects.all()), [past])

    def test_team_lead_mentor_cannot_manage_plans(self):
        plan = make_plan(publish=False)
        self.member("LeadMentor")

        self.action(plan, "publish")
        self.client.post(
            reverse("platform_admin:billing_plan_assign", args=[self.org.pk]),
            {"version": plan.pk, "start_month": "2027-01"},
        )

        plan.refresh_from_db()
        self.assertTrue(plan.is_draft)
        self.assertFalse(OrganizationPlanAssignment.objects.exists())
