"""Public views for guest forms (accessible without login)."""

from __future__ import annotations

from django.conf import settings
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from applications.rate_limiting import rate_limit_hit, rate_limited_response
from guest_forms.forms import GuestFormSubmissionForm
from guest_forms.models import GuestForm
from guest_forms.services import send_submission_confirmation_email
from momentum.client_ip import get_client_ip


def _request_organization(request):
    organization = getattr(request, "organization", None)
    if organization is None:
        raise Http404
    return organization


@method_decorator(never_cache, name="dispatch")
class GuestFormIndexView(View):
    """Display list of all active guest forms."""

    template_name = "guest_forms/index.html"

    def get(self, request):
        org = _request_organization(request)
        forms = (
            GuestForm.objects.for_organization(org)
            .filter(is_active=True)
            .order_by("display_order", "name")
        )
        context = {"forms": forms}
        return render(request, self.template_name, context)


@method_decorator(never_cache, name="dispatch")
class GuestFormDetailView(View):
    """Display a single guest form with download link and submission form."""

    template_name = "guest_forms/detail.html"

    def get(self, request, slug):
        org = _request_organization(request)
        guest_form = get_object_or_404(
            GuestForm.objects.for_organization(org), slug=slug, is_active=True
        )
        form = GuestFormSubmissionForm(guest_form=guest_form)

        context = {
            "guest_form": guest_form,
            "form": form,
        }
        return render(request, self.template_name, context)

    def post(self, request, slug):
        org = _request_organization(request)
        guest_form = get_object_or_404(
            GuestForm.objects.for_organization(org), slug=slug, is_active=True
        )
        form = GuestFormSubmissionForm(
            request.POST, request.FILES, guest_form=guest_form
        )

        if form.is_valid():
            client_ip = get_client_ip(request)
            if getattr(settings, "GUEST_FORM_RATE_LIMIT_ENABLED", False):
                window_seconds = getattr(
                    settings,
                    "GUEST_FORM_RATE_LIMIT_WINDOW_SECONDS",
                    3600,
                )
                for scope, key, limit in (
                    (
                        "guest_form_ip",
                        f"{org.pk}:{client_ip or 'unresolved'}",
                        getattr(settings, "GUEST_FORM_IP_LIMIT", 10),
                    ),
                    (
                        "guest_form_email",
                        f"{org.pk}:{form.cleaned_data['email'].strip().lower()}",
                        getattr(settings, "GUEST_FORM_EMAIL_LIMIT", 5),
                    ),
                ):
                    allowed, retry_after = rate_limit_hit(
                        scope, key, limit, window_seconds
                    )
                    if not allowed:
                        return rate_limited_response(
                            request,
                            retry_after,
                            return_url=reverse(
                                "guest_form_detail", args=[guest_form.slug]
                            ),
                            return_label="Return to the guest form",
                        )

            submission = form.save(commit=False)
            submission.organization = org
            submission.guest_form = guest_form
            submission.submitted_ip = client_ip
            submission.save()

            send_submission_confirmation_email(submission)

            return redirect("guest_form_submitted", slug=guest_form.slug)

        context = {
            "guest_form": guest_form,
            "form": form,
        }
        return render(request, self.template_name, context)


@method_decorator(never_cache, name="dispatch")
class GuestFormSubmittedView(View):
    """Confirmation page after successful submission."""

    template_name = "guest_forms/submitted.html"

    def get(self, request, slug):
        org = _request_organization(request)
        guest_form = get_object_or_404(
            GuestForm.objects.for_organization(org), slug=slug, is_active=True
        )
        return render(request, self.template_name, {"guest_form": guest_form})
