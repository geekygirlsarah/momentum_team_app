"""Superuser screens for plan versions and organization assignments."""

from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.generic import ListView, View

from audit.events import AuditEvent
from organizations.models import Organization
from organizations.platform_views import SuperuserRequiredMixin

from .audit import record
from .forms import (
    AgreementForm,
    CloseMonthForm,
    DiscountForm,
    PlanAssignmentForm,
    PlanVersionForm,
    ReleaseForm,
    TierFormSet,
)
from .models import (
    AgreementAcceptance,
    BillingAgreement,
    BillingPlanVersion,
    BillingStatement,
    BillingTier,
    OrganizationDiscount,
    OrganizationPlanAssignment,
)
from .pricing import tier_ranges
from .services import current_month
from .statements import close_month, release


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
        created = plan.pk is None
        with transaction.atomic():
            form.save()
            formset.save()
        record(
            request,
            plan,
            AuditEvent.RECORD_CREATED if created else AuditEvent.RECORD_UPDATED,
            notes="; ".join(str(tier) for tier in plan.tiers.all()),
        )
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
            record(request, plan)
            messages.success(request, f"Published '{plan.name}'.")
        elif action == "archive" and plan.status == status.PUBLISHED:
            plan.status = status.ARCHIVED
            plan.save(update_fields=["status"])
            record(request, plan)
            messages.success(
                request,
                f"Archived '{plan.name}'. Organizations already on it stay on it.",
            )
        elif action == "copy":
            copy = self._copy(plan)
            record(request, copy, AuditEvent.RECORD_CREATED)
            return redirect("platform_admin:billing_plan_edit", pk=copy.pk)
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
            assignment, created = OrganizationPlanAssignment.objects.update_or_create(
                organization=organization,
                start_month=form.cleaned_data["start_month"],
                defaults={
                    "version": form.cleaned_data["version"],
                    "agreement": form.cleaned_data["agreement"],
                },
            )
            record(
                request,
                assignment,
                AuditEvent.RECORD_CREATED if created else AuditEvent.RECORD_UPDATED,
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
            record(request, assignment, AuditEvent.RECORD_DELETED)
            assignment.delete()
            messages.success(request, "Plan assignment removed.")
        return _organization_page(organization)


class DiscountAddView(SuperuserRequiredMixin, View):
    def post(self, request, pk):
        organization = get_object_or_404(Organization, pk=pk)
        form = DiscountForm(
            request.POST,
            organization=organization,
            current_month=current_month(organization),
        )
        if form.is_valid():
            form.instance.organization = organization
            discount = form.save()
            record(request, discount, AuditEvent.RECORD_CREATED)
            messages.success(request, f"Added discount: {discount}.")
        else:
            for errors in form.errors.values():
                messages.error(request, " ".join(errors))
        return _organization_page(organization)


class DiscountRemoveView(SuperuserRequiredMixin, View):
    def post(self, request, pk, discount_pk):
        organization = get_object_or_404(Organization, pk=pk)
        discount = get_object_or_404(
            OrganizationDiscount.objects.for_organization(organization),
            pk=discount_pk,
        )
        if discount.start_month < current_month(organization):
            messages.error(request, "Discounts that already started are kept.")
        else:
            record(request, discount, AuditEvent.RECORD_DELETED)
            discount.delete()
            messages.success(request, "Discount removed.")
        return _organization_page(organization)


class AgreementListView(SuperuserRequiredMixin, ListView):
    template_name = "billing/platform/agreement_list.html"
    context_object_name = "agreements"
    queryset = BillingAgreement.objects.order_by("-created_at", "-pk")


class AgreementEditView(SuperuserRequiredMixin, View):
    """Create an agreement, or edit one that is still a draft."""

    def _agreement(self, pk):
        if pk is None:
            return BillingAgreement()
        return get_object_or_404(
            BillingAgreement, pk=pk, status=BillingPlanVersion.Status.DRAFT
        )

    def _render(self, request, form):
        return render(request, "billing/platform/agreement_form.html", {"form": form})

    def get(self, request, pk=None):
        return self._render(request, AgreementForm(instance=self._agreement(pk)))

    def post(self, request, pk=None):
        agreement = self._agreement(pk)
        created = agreement.pk is None
        form = AgreementForm(request.POST, instance=agreement)
        if not form.is_valid():
            return self._render(request, form)
        form.save()
        record(
            request,
            agreement,
            AuditEvent.RECORD_CREATED if created else AuditEvent.RECORD_UPDATED,
        )
        messages.success(request, f"Saved draft agreement '{agreement.title}'.")
        return redirect("platform_admin:billing_agreements")


class AgreementActionView(SuperuserRequiredMixin, View):
    """Publish, archive or copy an agreement."""

    def post(self, request, pk, action):
        agreement = get_object_or_404(BillingAgreement, pk=pk)
        status = BillingPlanVersion.Status
        if action == "publish" and agreement.is_draft:
            agreement.status = status.PUBLISHED
        elif action == "archive" and agreement.status == status.PUBLISHED:
            agreement.status = status.ARCHIVED
        elif action == "copy":
            copy = BillingAgreement.objects.create(
                title=f"{agreement.title[:140]} (copy)", body=agreement.body
            )
            record(request, copy, AuditEvent.RECORD_CREATED)
            return redirect("platform_admin:billing_agreement_edit", pk=copy.pk)
        else:
            messages.error(request, "That action is not available.")
            return redirect("platform_admin:billing_agreements")
        agreement.save(update_fields=["status"])
        record(request, agreement)
        messages.success(
            request, f"'{agreement.title}' is now {agreement.get_status_display()}."
        )
        return redirect("platform_admin:billing_agreements")


class StatementListView(SuperuserRequiredMixin, View):
    """Review statements and close completed months."""

    def _render(self, request, form):
        statements = BillingStatement.objects.order_by(
            "status", "-month", "organization_name"
        )
        page = Paginator(statements, 50).get_page(request.GET.get("page"))
        accepted = {}
        for org_id, plan_id, start in AgreementAcceptance.objects.filter(
            organization__in=[s.organization_id for s in page]
        ).values_list("organization_id", "plan_version_id", "service_start"):
            accepted[(org_id, plan_id)] = start
        for statement in page:
            statement.service_start = accepted.get(
                (statement.organization_id, statement.plan_version_id)
            )
        return render(
            request,
            "billing/platform/statement_list.html",
            {"form": form, "page_obj": page},
        )

    def get(self, request):
        previous = timezone.localdate().replace(day=1) - timedelta(days=1)
        return self._render(
            request, CloseMonthForm(initial={"month": f"{previous:%Y-%m}"})
        )

    def post(self, request):
        form = CloseMonthForm(request.POST)
        if not form.is_valid():
            return self._render(request, form)
        drafts = close_month(form.cleaned_data["month"])
        for statement in drafts:
            record(request, statement, notes="Draft calculated")
        if drafts:
            messages.success(request, f"Wrote {len(drafts)} draft statement(s).")
        else:
            messages.info(
                request,
                "Nothing to draft. The month may not be over, no team had a plan, "
                "or its statements are already released.",
            )
        return redirect("platform_admin:billing_statements")


class StatementReleaseView(SuperuserRequiredMixin, View):
    def post(self, request, pk):
        statement = get_object_or_404(BillingStatement, pk=pk)
        form = ReleaseForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Enter a valid custom price.")
        else:
            try:
                statement = release(statement, form.cleaned_data["custom_amount"])
            except ValidationError as error:
                messages.error(request, " ".join(error.messages))
            else:
                record(request, statement, notes="Released")
                messages.success(request, f"Released {statement}.")
        return redirect("platform_admin:billing_statements")
