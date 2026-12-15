from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View

from ..models import (
    Adult,
    MentorOnboardingApprovalConfirmation,
    MentorOnboardingStep,
    MentorOnboardingStepCompletion,
)
from ..permission_views import get_user_role, user_is_lead_mentor


def _mentor_for_request(request, pk):
    organization = getattr(request, "organization", None)
    if organization is None:
        raise Http404
    mentor = get_object_or_404(
        Adult.objects.for_organization(organization)
        .filter(organization=organization, is_mentor=True)
        .select_related("user"),
        pk=pk,
    )
    return organization, mentor


class MentorOnboardingStepView(LoginRequiredMixin, View):
    def post(self, request, pk, step_pk):
        organization, mentor = _mentor_for_request(request, pk)
        step = get_object_or_404(
            MentorOnboardingStep.objects.for_organization(organization).filter(
                organization=organization, is_active=True
            ),
            pk=step_pk,
        )
        is_lead = user_is_lead_mentor(request.user, organization)
        is_own_mentor = (
            mentor.user_id == request.user.pk
            and get_user_role(request.user, org=organization) == "Mentor"
        )
        if not is_lead and not (is_own_mentor and step.mentor_can_complete):
            raise Http404

        completed_value = request.POST.get("completed")
        if completed_value not in ("true", "false"):
            return HttpResponseBadRequest("Choose whether the step is complete.")

        completions = MentorOnboardingStepCompletion.objects.for_organization(
            organization
        ).filter(
            organization=organization,
            adult=mentor,
            adult__organization=organization,
            step=step,
            step__organization=organization,
        )
        if completed_value == "true":
            completions.get_or_create(
                defaults={"completed_by": request.user},
                organization=organization,
                adult=mentor,
                step=step,
            )
        else:
            completions.delete()

        return redirect(reverse("adult_detail", args=[mentor.pk]))


class MentorOnboardingApplicationApprovalView(LoginRequiredMixin, View):
    def post(self, request, pk):
        from applications.models import Application

        organization, mentor = _mentor_for_request(request, pk)
        if not user_is_lead_mentor(request.user, organization):
            raise Http404

        linked_application_exists = (
            Application.objects.for_organization(organization)
            .filter(
                organization=organization,
                applicant_type=Application.Type.MENTOR,
                converted_mentor_adult_id=mentor.pk,
                converted_mentor_adult__organization=organization,
            )
            .exists()
        )
        if linked_application_exists:
            raise Http404

        confirmed_value = request.POST.get("confirmed")
        if confirmed_value not in ("true", "false"):
            return HttpResponseBadRequest("Choose whether approval is confirmed.")

        confirmations = MentorOnboardingApprovalConfirmation.objects.for_organization(
            organization
        ).filter(
            organization=organization,
            adult=mentor,
            adult__organization=organization,
        )
        if confirmed_value == "true":
            confirmations.get_or_create(
                defaults={"confirmed_by": request.user},
                organization=organization,
                adult=mentor,
            )
        else:
            confirmations.delete()

        return redirect(reverse("adult_detail", args=[mentor.pk]))
