from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from django.urls import reverse

from audit.models import AuditLog
from billing.models import (
    AgreementAcceptance,
    BillingAgreement,
    BillingStatement,
    OrganizationDiscount,
    OrganizationPlanAssignment,
    StudentMonthCount,
)
from billing.offers import service_start
from billing.statements import close_month, release
from billing.views import can_accept
from momentum.tests.scoped_auth import scoped_login

from .test_plans import JANUARY, BillingViewTestCase, make_plan

DECEMBER = date(2026, 12, 1)
FEBRUARY = date(2027, 2, 1)
BANNER = "waiting to be accepted. <a"


def make_agreement(publish=True, **kwargs):
    kwargs.setdefault("title", "Terms")
    kwargs.setdefault("body", "Placeholder wording.")
    return BillingAgreement.objects.create(
        status="published" if publish else "draft", **kwargs
    )


class AgreementTestCase(BillingViewTestCase):
    def offer(self, month=JANUARY, organization=None, plan=None):
        return OrganizationPlanAssignment.objects.create(
            organization=organization or self.org,
            version=plan or make_plan(),
            start_month=month,
            agreement=make_agreement(),
        )

    def login_superuser(self):
        user = get_user_model().objects.create_superuser(
            username="root", email="root@example.test", password=None
        )
        scoped_login(self.client, user, platform=True)
        return user

    def form_data(self):
        context = self.client.get(reverse("billing:accept")).context
        return {
            "assignment": context["assignment"].pk,
            "digest": context["agreement"].digest,
            "terms": context["fingerprint"],
            "authorized": "1",
        }

    def pending(self):
        self.org.refresh_from_db()
        return self.org.billing_acceptance_pending


class AcceptanceTests(AgreementTestCase):
    def test_lead_mentor_accepts_once(self):
        self.offer()
        user = self.member("LeadMentor")
        url = reverse("billing:accept")

        self.assertContains(self.client.get(url), "Placeholder wording.")
        self.assertFalse(AgreementAcceptance.objects.exists())
        data = self.form_data()
        self.assertTrue(self.pending())
        self.client.post(url, data)
        self.client.post(url, data)

        acceptance = AgreementAcceptance.objects.get()
        self.assertEqual(acceptance.accepted_by, user)
        self.assertEqual(acceptance.service_start, FEBRUARY)
        self.assertEqual(acceptance.terms["tiers"][0]["monthly_price"], "30.00")
        self.assertFalse(self.pending())
        self.assertTrue(
            AuditLog.objects.filter(
                organization=self.org, notes="Billing agreement accepted"
            ).exists()
        )
        with self.assertRaises(ValidationError):
            acceptance.save()
        self.assertContains(
            self.client.get(reverse("billing:overview")), "Accepted agreements"
        )

    def test_box_and_current_offer_are_required(self):
        assignment = self.offer()
        self.member("LeadMentor")
        url = reverse("billing:accept")
        data = self.form_data()

        self.client.post(url, {**data, "authorized": ""})
        assignment.version = make_plan("Dearer")
        assignment.save()
        self.client.post(url, data)

        self.assertFalse(AgreementAcceptance.objects.exists())

    def test_other_roles_cannot_accept(self):
        assignment = self.offer()
        data = {
            "assignment": assignment.pk,
            "digest": assignment.agreement.digest,
            "authorized": "1",
        }
        for role in ("Mentor", "Parent", "Student"):
            with self.subTest(role=role):
                self.member(role)
                response = self.client.post(reverse("billing:accept"), data)
                self.assertEqual(response.status_code, 302)
        self.assertFalse(AgreementAcceptance.objects.exists())

    def test_platform_staff_can_view_but_not_accept(self):
        self.offer()
        self.member("LeadMentor")
        data = self.form_data()
        url = reverse("billing:accept")

        session = self.client.session
        session["impersonator_id"] = 999999
        session.save()
        self.assertContains(self.client.get(url), "Only your team")
        self.client.post(url, data)

        # Superusers cannot sign in on a team host; the guard is a second layer.
        request = RequestFactory().get(url)
        request.organization, request.session = self.org, {}
        request.user = get_user_model().objects.create_superuser(
            username="root", email="root@example.test", password=None
        )
        self.assertFalse(can_accept(request))

        self.assertFalse(AgreementAcceptance.objects.exists())

    def test_banner_is_only_for_lead_mentors_with_something_to_accept(self):
        self.member("LeadMentor")
        page = reverse("portal_settings")
        self.assertNotContains(self.client.get(page), BANNER)

        assignment = self.offer()
        self.assertContains(self.client.get(page), BANNER)

        assignment.delete()
        self.assertNotContains(self.client.get(page), BANNER)

    def test_service_starts_on_a_first_of_month(self):
        assignment = OrganizationPlanAssignment(start_month=JANUARY)
        for today, start in (
            (JANUARY, JANUARY),
            (date(2027, 1, 2), FEBRUARY),
            (date(2026, 11, 15), JANUARY),
        ):
            with self.subTest(today=today):
                self.assertEqual(service_start(assignment, today), start)

    def test_published_wording_is_locked(self):
        agreement = make_agreement()
        agreement.body = "Changed"

        with self.assertRaises(ValidationError):
            agreement.save()
        with self.assertRaises(ValidationError):
            agreement.delete()


class DiscountTests(AgreementTestCase):
    def add(self, **data):
        values = {
            "kind": "percent",
            "value": "10",
            "start_month": "2027-01",
            "months": "3",
            **data,
        }
        return self.client.post(
            reverse("platform_admin:billing_discount_add", args=[self.org.pk]), values
        )

    def test_invalid_and_overlapping_discounts_are_rejected(self):
        self.login_superuser()
        self.add(value="101")
        self.add(start_month="2026-12")
        self.assertFalse(OrganizationDiscount.objects.exists())

        self.add()
        self.add(start_month="2027-03")
        self.add(start_month="2027-04")

        self.assertEqual(OrganizationDiscount.objects.count(), 2)

    def test_estimate_applies_discount_for_its_months_only(self):
        self.offer()
        OrganizationDiscount.objects.create(
            organization=self.org,
            kind="percent",
            value=Decimal("10"),
            start_month=JANUARY,
            months=1,
        )
        self.member("LeadMentor")

        response = self.client.get(reverse("billing:overview"))

        self.assertEqual(response.context["estimate"]["total"], Decimal("27.00"))
        self.assertContains(response, "10% off")

    def test_fixed_discount_never_goes_below_zero(self):
        discount = OrganizationDiscount(kind="fixed", value=Decimal("50"))

        self.assertEqual(discount.amount_off(Decimal("30")), Decimal("30"))


class StatementTests(AgreementTestCase):
    def count(self, students, month=DECEMBER, organization=None):
        StudentMonthCount.objects.bulk_create(
            StudentMonthCount(
                organization=organization or self.org,
                month=month,
                student_id=number,
                in_running_program=True,
            )
            for number in range(students)
        )

    def test_only_completed_months_are_closed(self):
        self.offer(month=DECEMBER)
        self.count(1)

        self.assertEqual(close_month(JANUARY), [])
        (statement,) = close_month(DECEMBER)

        self.assertEqual(statement.total_amount, Decimal("30.00"))

    def test_drafts_recalculate_until_released(self):
        self.offer(month=DECEMBER)
        close_month(DECEMBER)
        self.count(40)
        (statement,) = close_month(DECEMBER)
        self.assertEqual(statement.total_amount, Decimal("50.00"))

        released = release(statement)

        self.assertEqual(close_month(DECEMBER), [])
        released.total_amount = Decimal("1")
        with self.assertRaises(ValidationError):
            released.save()
        with self.assertRaises(ValidationError):
            released.delete()

    def test_counts_above_the_largest_tier_need_a_price(self):
        self.offer(month=DECEMBER)
        self.count(200)
        (statement,) = close_month(DECEMBER)

        with self.assertRaises(ValidationError):
            release(statement)
        released = release(statement, Decimal("120.00"))

        self.assertEqual(released.total_amount, Decimal("120.00"))

    def test_team_sees_only_its_own_released_statements(self):
        plan = make_plan()
        self.offer(month=DECEMBER, plan=plan)
        self.offer(month=DECEMBER, plan=plan, organization=self.other)
        mine, theirs = close_month(DECEMBER)
        self.member("LeadMentor")

        def get(statement):
            return self.client.get(reverse("billing:statement", args=[statement.pk]))

        self.assertEqual(get(mine).status_code, 302)
        release(mine)
        release(theirs)

        self.assertContains(get(mine), "no payment is required")
        self.assertEqual(get(theirs).status_code, 302)
        self.member("Mentor")
        self.assertEqual(get(mine).status_code, 302)

    def test_platform_close_and_release(self):
        self.offer(month=DECEMBER)
        root = self.login_superuser()
        url = reverse("platform_admin:billing_statements")

        self.client.post(url, {"month": "2026-12"})
        statement = BillingStatement.objects.get()
        self.assertContains(self.client.get(url), self.org.name)
        self.client.post(
            reverse("platform_admin:billing_statement_release", args=[statement.pk])
        )

        statement.refresh_from_db()
        self.assertTrue(statement.is_released)
        self.assertEqual(
            AuditLog.objects.filter(actor=root, notes="Released").count(), 1
        )

    def test_team_lead_mentor_cannot_use_platform_billing(self):
        self.offer(month=DECEMBER)
        self.member("LeadMentor")

        self.client.post(
            reverse("platform_admin:billing_statements"), {"month": "2026-12"}
        )
        self.client.post(
            reverse("platform_admin:billing_agreement_create"),
            {"title": "Mine", "body": "Mine"},
        )
        self.client.post(
            reverse("platform_admin:billing_discount_add", args=[self.org.pk]),
            {"kind": "percent", "value": "100", "start_month": "2027-01", "months": 1},
        )

        self.assertFalse(BillingStatement.objects.exists())
        self.assertFalse(BillingAgreement.objects.filter(title="Mine").exists())
        self.assertFalse(OrganizationDiscount.objects.exists())

    def test_platform_agreement_pages(self):
        self.login_superuser()
        self.client.post(
            reverse("platform_admin:billing_agreement_create"),
            {"title": "New terms", "body": "Wording"},
        )
        agreement = BillingAgreement.objects.get()
        self.client.post(
            reverse(
                "platform_admin:billing_agreement_action",
                args=[agreement.pk, "publish"],
            )
        )

        agreement.refresh_from_db()
        self.assertFalse(agreement.is_draft)
        self.assertContains(
            self.client.get(reverse("platform_admin:billing_agreements")), "New terms"
        )
        self.assertContains(
            self.client.get(
                reverse("platform_admin:organization_detail", args=[self.org.pk])
            ),
            "New terms",
        )
