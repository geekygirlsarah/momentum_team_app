"""Superuser screens for plan versions and organization assignments."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.generic import ListView, View

from organizations.models import Organization
from organizations.platform_views import SuperuserRequiredMixin

from .forms import PlanAssignmentForm, PlanVersionForm, TierFormSet
from .models import BillingPlanVersion, BillingTier, OrganizationPlanAssignment
from .pricing import tier_ranges
from .services import current_month


class PlanListView(SuperuserRequiredMixin, ListView):
    template_name = "billing/platform/plan_list.html"
    context_object_name = "plans"

    def get_queryset(self):
        return BillingPlanVersion.objects.prefetch_related("tiers").order_by(
            "-created_at", "-pk"
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        for plan in context["plans"]:
            plan.ranges = tier_ranges(plan)
        return context


class PlanEditView(SuperuserRequiredMixin, View):
    """Create a plan, or edit one that is still a draft."""

    def _render(self, request, form, formset):
        return render(
            request,
            "billing/platform/plan_form.html",
            {"form": form, "formset": formset},
        )

    def _plan(self, pk):
        if pk is None:
            return BillingPlanVersion()
        return get_object_or_404(
            BillingPlanVersion, pk=pk, status=BillingPlanVersion.Status.DRAFT
        )

    def get(self, request, pk=None):
        plan = self._plan(pk)
        return self._render(
            request, PlanVersionForm(instance=plan), TierFormSet(instance=plan)
        )

    def post(self, request, pk=None):
        plan = self._plan(pk)
        form = PlanVersionForm(request.POST, instance=plan)
        formset = TierFormSet(request.POST, instance=plan)
        if not (form.is_valid() and formset.is_valid()):
            return self._render(request, form, formset)
        with transaction.atomic():
            form.save()
            formset.save()
        messages.success(request, f"Saved draft plan '{plan.name}'.")
        return redirect("platform_admin:billing_plans")


class PlanActionView(SuperuserRequiredMixin, View):
    """Publish, archive or copy a plan."""

    def post(self, request, pk, action):
        plan = get_object_or_404(BillingPlanVersion, pk=pk)
        status = BillingPlanVersion.Status
        if action == "publish" and plan.is_draft and plan.tiers.exists():
            plan.status = status.PUBLISHED
            plan.save(update_fields=["status"])
            messages.success(request, f"Published '{plan.name}'.")
        elif action == "archive" and plan.status == status.PUBLISHED:
            plan.status = status.ARCHIVED
            plan.save(update_fields=["status"])
            messages.success(
                request,
                f"Archived '{plan.name}'. Organizations already on it stay on it.",
            )
        elif action == "copy":
            return redirect("platform_admin:billing_plan_edit", pk=self._copy(plan).pk)
        else:
            messages.error(request, "That action is not available for this plan.")
        return redirect("platform_admin:billing_plans")

    @transaction.atomic
    def _copy(self, plan):
        name = f"{plan.name[:90]} (copy)"
        number = 2
        while BillingPlanVersion.objects.filter(name=name).exists():
            name = f"{plan.name[:85]} (copy {number})"
            number += 1
        copy = BillingPlanVersion.objects.create(
            name=name,
            counting_rule=plan.counting_rule,
            grace_percent=plan.grace_percent,
        )
        for tier in plan.tiers.all():
            BillingTier.objects.create(
                version=copy,
                name=tier.name,
                student_limit=tier.student_limit,
                monthly_price=tier.monthly_price,
            )
        return copy


def _organization_page(organization):
    url = reverse("platform_admin:organization_detail", args=[organization.pk])
    return redirect(f"{url}#billing-plan")


class PlanAssignView(SuperuserRequiredMixin, View):
    def post(self, request, pk):
        organization = get_object_or_404(Organization, pk=pk)
        form = PlanAssignmentForm(
            request.POST, current_month=current_month(organization)
        )
        if form.is_valid():
            assignment, _ = OrganizationPlanAssignment.objects.update_or_create(
                organization=organization,
                start_month=form.cleaned_data["start_month"],
                defaults={"version": form.cleaned_data["version"]},
            )
            messages.success(
                request,
                f"{organization.name} is on '{assignment.version}' from "
                f"{assignment.start_month:%B %Y}.",
            )
        else:
            for errors in form.errors.values():
                messages.error(request, " ".join(errors))
        return _organization_page(organization)


class PlanUnassignView(SuperuserRequiredMixin, View):
    def post(self, request, pk, assignment_pk):
        organization = get_object_or_404(Organization, pk=pk)
        assignment = get_object_or_404(
            OrganizationPlanAssignment.objects.for_organization(organization),
            pk=assignment_pk,
        )
        if assignment.start_month < current_month(organization):
            messages.error(request, "Plans that started in past months are kept.")
        else:
            assignment.delete()
            messages.success(request, "Plan assignment removed.")
        return _organization_page(organization)
