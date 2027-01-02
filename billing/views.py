"""Read-only billing pages for an organization's Lead Mentors."""

from datetime import datetime

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import Paginator
from django.http import Http404
from django.views.generic import TemplateView

from organizations.utils import get_organization_localdate, get_organization_timezone
from programs.models import Enrollment, Student
from programs.views.notifications import OrganizationLeadMentorRequiredMixin

from .models import BillingPlanVersion, StudentMonthCount
from .pricing import (
    assignment_in,
    assignments_for,
    billable_count,
    estimate,
    tier_ranges,
)
from .services import current_month, is_running, monthly_count_summary

HISTORY_MONTHS = 24


class BillingPageMixin(LoginRequiredMixin, OrganizationLeadMentorRequiredMixin):
    """Lead Mentors only. Without a plan there is nothing to estimate."""

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        organization = self.request.organization
        assignments = assignments_for(organization)
        if not assignments:
            context["assignment"] = None
            return context
        this_month = current_month(organization)

        history = []
        for row in monthly_count_summary(organization, limit=HISTORY_MONTHS):
            assignment = assignment_in(assignments, row["month"])
            entry = {"month": row["month"], "assignment": assignment, **row}
            if assignment:
                version = assignment.version
                entry["estimate"] = estimate(version, billable_count(row, version))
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
                "estimate": estimate(version, billable_count(selected, version)),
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
        if context["assignment"] is None:
            return context
        organization = self.request.organization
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


class BillingPrintView(BillingPageMixin, TemplateView):
    """A printable estimate. It deliberately lists no student names."""

    template_name = "billing/print.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if context["assignment"] is None:
            raise Http404
        return context
