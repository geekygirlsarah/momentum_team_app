"""Read-only billing pages for an organization's Lead Mentors."""

from datetime import datetime

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import TemplateView, View

from audit.events import AuditEvent
from organizations.utils import get_organization_localdate, get_organization_timezone
from programs.models import Enrollment, Student
from programs.permission_views import user_is_lead_mentor
from programs.views.notifications import OrganizationLeadMentorRequiredMixin

from .audit import record
from .models import (
    AgreementAcceptance,
    BillingPlanVersion,
    BillingStatement,
    OrganizationDiscount,
    StudentMonthCount,
)
from .offers import (
    accept,
    fingerprint,
    offer_terms,
    offered_discount,
    pending_assignment,
    refresh_pending_flag,
    service_start,
)
from .pricing import (
    assignment_in,
    assignments_for,
    billable_count,
    discount_for,
    estimate,
    tier_ranges,
    with_discount,
)
from .services import current_month, is_running, monthly_count_summary

HISTORY_MONTHS = 24


class BillingPageMixin(LoginRequiredMixin, OrganizationLeadMentorRequiredMixin):
    """Lead Mentors only. Without a plan there is nothing to estimate."""

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        organization = self.request.organization
        assignments = assignments_for(organization)
        context["statements"] = BillingStatement.objects.for_organization(
            organization
        ).filter(status=BillingStatement.Status.RELEASED)
        if not assignments:
            context["assignment"] = None
            return context
        this_month = current_month(organization)
        discounts = list(OrganizationDiscount.objects.for_organization(organization))

        history = []
        for row in monthly_count_summary(organization, limit=HISTORY_MONTHS):
            assignment = assignment_in(assignments, row["month"])
            entry = {"month": row["month"], "assignment": assignment, **row}
            if assignment:
                version = assignment.version
                entry["estimate"] = with_discount(
                    estimate(version, billable_count(row, version)),
                    discount_for(organization, row["month"], discounts),
                )
            history.append(entry)

        month = self._selected_month(this_month, history)
        selected = next(entry for entry in history if entry["month"] == month)
        # Before the first plan starts, preview the upcoming one.
        assignment = selected["assignment"] or assignments[0]
        version = assignment.version
        context.update(
            {
                "month": month,
                "is_current_month": month == this_month,
                "assignment": assignment,
                "not_started": selected["assignment"] is None,
                "version": version,
                "estimate": with_discount(
                    estimate(version, billable_count(selected, version)),
                    discount_for(organization, month, discounts),
                ),
                "ranges": tier_ranges(version),
                "history": history,
                "time_zone": get_organization_timezone(organization),
                "next_assignment": next(
                    (a for a in assignments if a.start_month > month), None
                ),
            }
        )
        return context

    def _selected_month(self, this_month, history):
        value = self.request.GET.get("month")
        if not value:
            return this_month
        try:
            month = datetime.strptime(value, "%Y-%m").date()
        except ValueError:
            raise Http404
        if month not in [entry["month"] for entry in history]:
            raise Http404
        return month


class BillingOverviewView(BillingPageMixin, TemplateView):
    template_name = "billing/overview.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        organization = self.request.organization
        # Also clears a banner left behind by an assignment that has lapsed.
        refresh_pending_flag(organization.pk)
        context["pending"] = pending_assignment(organization)
        context["can_accept"] = can_accept(self.request)
        context["accepted"] = (
            AgreementAcceptance.objects.for_organization(organization)
            .select_related("agreement", "plan_version")
            .all()
        )
        if context["assignment"] is None:
            return context
        rows = (
            StudentMonthCount.objects.for_organization(organization)
            .filter(month=context["month"])
            .order_by("first_counted_at", "pk")
        )
        running_only = (
            context["version"].counting_rule
            == BillingPlanVersion.CountingRule.RUNNING_PROGRAM
        )
        if running_only:
            rows = rows.filter(in_running_program=True)
        page = Paginator(rows, 50).get_page(self.request.GET.get("page"))
        context["page_obj"] = page
        context["roster"] = self._roster(page.object_list, running_only)
        return context

    def _roster(self, rows, running_only):
        organization = self.request.organization
        ids = [row.student_id for row in rows]
        students = {
            student.pk: student
            for student in Student.all_objects.for_organization(organization).filter(
                pk__in=ids
            )
        }
        today = get_organization_localdate(organization)
        programs, counting = {}, set()
        enrollments = (
            Enrollment.objects.for_organization(organization)
            .filter(
                student_id__in=ids,
                active=True,
                program__organization=organization,
            )
            .select_related("program", "student")
            .order_by("program__name")
        )
        for enrollment in enrollments:
            program = enrollment.program
            programs.setdefault(enrollment.student_id, []).append(program.name)
            if not running_only or is_running(
                today,
                enrollment.student.graduated,
                program.active,
                program.start_date,
                program.end_date,
            ):
                counting.add(enrollment.student_id)
        return [
            {
                "student": students.get(row.student_id),
                "first_counted_at": row.first_counted_at,
                "programs": programs.get(row.student_id, []),
                "still_qualifies": row.student_id in counting,
            }
            for row in rows
        ]


def can_accept(request):
    """Only the team's own Lead Mentors, never platform staff acting for them."""
    return bool(
        not request.user.is_superuser
        and not request.session.get("impersonator_id")
        and user_is_lead_mentor(request.user, org=request.organization)
    )


class AcceptView(LoginRequiredMixin, OrganizationLeadMentorRequiredMixin, View):
    """Review and accept the plan and agreement. Only a POST records anything."""

    def get(self, request):
        organization = request.organization
        assignment = pending_assignment(organization)
        if assignment is None:
            refresh_pending_flag(organization.pk)
            messages.info(request, "There is nothing to accept.")
            return redirect("billing:overview")
        start = service_start(assignment, get_organization_localdate(organization))
        return render(
            request,
            "billing/accept.html",
            {
                "assignment": assignment,
                "agreement": assignment.agreement,
                "terms": offer_terms(assignment, offered_discount(organization, start)),
                "service_start": start,
                "fingerprint": fingerprint(assignment),
                "can_accept": can_accept(request),
            },
        )

    def post(self, request):
        if not can_accept(request):
            messages.error(request, "Only your team's Lead Mentors can accept this.")
            return redirect("billing:overview")
        assignment = pending_assignment(request.organization)
        if assignment is None:
            return redirect("billing:overview")
        shown = request.POST.get("assignment"), request.POST.get("digest")
        current = str(assignment.pk), assignment.agreement.digest
        if shown != current or request.POST.get("terms") != fingerprint(assignment):
            messages.error(request, "The offer changed. Please review it again.")
            return redirect("billing:accept")
        if not request.POST.get("authorized"):
            messages.error(request, "Tick the box to confirm you can accept.")
            return redirect("billing:accept")
        acceptance, created = accept(assignment, request.user)
        if created:
            record(
                request,
                acceptance,
                AuditEvent.RECORD_CREATED,
                organization=request.organization,
                notes="Billing agreement accepted",
            )
        messages.success(request, "Thank you. Your acceptance is recorded.")
        return redirect("billing:overview")


class StatementView(
    LoginRequiredMixin, OrganizationLeadMentorRequiredMixin, TemplateView
):
    template_name = "billing/statement.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["statement"] = get_object_or_404(
            BillingStatement.objects.for_organization(self.request.organization),
            pk=self.kwargs["pk"],
            status=BillingStatement.Status.RELEASED,
        )
        return context


class BillingPrintView(BillingPageMixin, TemplateView):
    """A printable estimate. It deliberately lists no student names."""

    template_name = "billing/print.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if context["assignment"] is None:
            raise Http404
        return context
