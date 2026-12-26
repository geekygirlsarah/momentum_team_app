import logging
import mimetypes
import os

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Prefetch, Value
from django.db.models.functions import Coalesce, Lower, NullIf
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse, reverse_lazy
from django.utils.http import content_disposition_header
from django.views import View
from django.views.generic import CreateView, DetailView, FormView, ListView, UpdateView

from applications.rate_limiting import rate_limited_response
from audit.mixins import SensitiveDataViewMixin
from organizations.models import UserOrganizationMembership

from ..constants import RELATIONSHIP_CHOICES
from ..forms import AdultForm, ParentMergeForm
from ..mentor_onboarding import populate_mentor_onboarding_progress
from ..models import (
    Adult,
    AdultStudentRelationship,
    EmailDeliveryEvent,
    Enrollment,
    MentorOnboardingApprovalConfirmation,
    Program,
    Student,
)
from ..models.adults import BackgroundCheck
from ..permission_views import (
    LeadMentorRequiredMixin,
    PassUserToFormMixin,
    get_user_role,
)
from ..utils import (
    active_alumni,
    active_parents,
    get_safe_url,
)
from ..utils.merges import (
    _carry_over_missing_parent_fields,
    _merge_parent_role_flags,
    _transfer_parent_related_records,
    _transfer_parent_relationships,
    perform_parent_merge,
)
from ..utils.profile_rate_limit import (
    RateLimitCacheUnavailable,
    check_profile_rate_limit,
)
from .merge_confirmation import RecordMergePreviewMixin
from .mixins import (
    BackgroundChecksInlineMixin,
    DynamicPermissionMixin,
    DynamicReadPermissionMixin,
    DynamicWritePermissionMixin,
    LogFormSaveMixin,
    SortableListViewMixin,
    TenantLeadMentorPermissionRequiredMixin,
)


def _for_request_organization(model, request):
    organization = getattr(request, "organization", None)
    if organization is None:
        return model.objects.none()
    return model.objects.for_organization(organization)


class AdultRoleWarningMixin:
    """After a Lead Mentor saves an adult's roles, point out access gaps.

    Unticking Parent keeps the adult's student links (so a mistake is easy to
    undo) but ends their parent access; say so instead of leaving it silent.
    """

    def warn_about_role_gaps(self, form):
        organization = getattr(self.request, "organization", None)
        if "is_parent" in form.fields and organization is not None:
            adult = self.object
            # A new student link in this submit may have ticked Parent.
            adult.refresh_from_db(fields=["is_parent"])
            name = adult.display_name
            if not adult.is_parent:
                linked = (
                    AdultStudentRelationship.objects.for_organization(organization)
                    .filter(adult=adult, student__organization=organization)
                    .count()
                )
                if linked:
                    messages.warning(
                        self.request,
                        f"{name} is still linked to {linked} student(s) but is not "
                        "marked as a Parent, so they no longer have parent access "
                        "to them. The links were kept: tick Parent again to restore "
                        "access, or remove the links if they are wrong.",
                    )
            if adult.user_id and not (
                adult.is_parent or adult.is_mentor or adult.is_alumni
            ):
                messages.warning(
                    self.request,
                    f"{name} has no Parent, Mentor, or Alumni role ticked, so their "
                    "login no longer gives them those roles on this team.",
                )


class AdultsListView(
    LoginRequiredMixin, DynamicReadPermissionMixin, SortableListViewMixin, ListView
):
    model = Adult
    template_name = "adults/list.html"
    context_object_name = "adults"
    section = "adult_info"

    sort_fields = {
        "name": (Lower("sort_first"), Lower("last_name")),
        "email": Lower("personal_email"),
        "phone": "phone_number",
        "login_enabled": "login_enabled",
    }
    default_sort_field = "name"

    def apply_sorting(self, qs):
        # Always prepend -login_enabled to sorting if not already sorting by login_enabled
        sort = self.get_sort_field()
        qs = super().apply_sorting(qs)
        if sort != "login_enabled":
            qs = qs.order_by("-login_enabled", *qs.query.order_by)
        return qs

    def get_queryset(self):
        organization = getattr(self.request, "organization", None)
        email_delivery_events = (
            EmailDeliveryEvent.objects.verified_for_organization(organization)
            .filter(
                resolved=False,
                event_type__in=[
                    EmailDeliveryEvent.EVENT_BOUNCED,
                    EmailDeliveryEvent.EVENT_COMPLAINT,
                ],
            )
            .select_related(
                "student", "adult", "application__program", "trusted_mapping"
            )
        )
        qs = (
            Adult.objects.for_organization(organization)
            .annotate(
                sort_first=Coalesce(
                    NullIf("preferred_first_name", Value("")), "legal_first_name"
                )
            )
            .prefetch_related(
                "students",
                Prefetch("email_delivery_events", queryset=email_delivery_events),
                "background_checks__check_type",
            )
        )
        program_id = self.kwargs.get("program_id")
        if program_id:
            qs = qs.filter(students__enrollment__program_id=program_id).distinct()

        role = get_user_role(self.request.user, org=self.request.organization)
        if role == "Parent":
            try:
                adult = self.request.user.adult_profile
                qs = qs.filter(pk=adult.pk)
            except (Adult.DoesNotExist, AttributeError):
                qs = Adult.objects.none()
        elif role == "Mentor":
            qs = qs.filter(
                is_parent=True, students__enrollment__program__active=True
            ).distinct()
        return self.apply_sorting(qs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        ctx["role"] = get_user_role(self.request.user, org=self.request.organization)
        program_id = self.kwargs.get("program_id")
        if program_id:
            ctx["program"] = get_object_or_404(
                _for_request_organization(Program, self.request), pk=program_id
            )

        adults = list(ctx.get("adults") or ctx.get("object_list") or [])
        ctx["total_adults_count"] = len(adults)
        ctx["parents_count"] = sum(1 for a in adults if a.is_parent)
        ctx["mentors_count"] = sum(1 for a in adults if a.is_mentor)
        ctx["alumni_count"] = sum(1 for a in adults if a.is_alumni)
        return ctx


class ParentListView(LoginRequiredMixin, SortableListViewMixin, ListView):
    model = Adult
    template_name = "parents/list.html"
    context_object_name = "parents"

    sort_fields = {
        "name": (Lower("sort_first"), Lower("last_name")),
        "email": Lower("personal_email"),
        "phone": "phone_number",
    }
    default_sort_field = "name"

    def get_queryset(self):
        organization = getattr(self.request, "organization", None)
        if organization is None:
            return Adult.objects.none()
        relationships = (
            AdultStudentRelationship.objects.for_organization(organization)
            .filter(
                adult__organization=organization,
                student__organization=organization,
            )
            .select_related("student")
        )
        qs = (
            active_parents(organization)
            .annotate(
                sort_first=Coalesce(
                    NullIf("preferred_first_name", Value("")), "legal_first_name"
                )
            )
            .prefetch_related(
                Prefetch(
                    "adultstudentrelationship_set",
                    queryset=relationships,
                    to_attr="tenant_student_relationships",
                )
            )
        )
        program_id = self.kwargs.get("program_id")
        if program_id:
            program = get_object_or_404(
                Program.objects.for_organization(organization), pk=program_id
            )
            eligible_adult_ids = relationships.filter(
                student__enrollment__program=program,
                student__enrollment__organization=organization,
            ).values("adult_id")
            qs = qs.filter(pk__in=eligible_adult_ids)

        role = get_user_role(self.request.user, org=organization)
        if role == "Parent":
            try:
                adult = self.request.user.adult_profile
                if adult.organization_id != organization.pk:
                    return Adult.objects.none()
                student_ids = relationships.filter(adult=adult).values("student_id")
                qs = qs.filter(
                    pk__in=relationships.filter(student_id__in=student_ids).values(
                        "adult_id"
                    )
                )
            except:
                qs = Adult.objects.none()
        elif role == "Student":
            try:
                student = self.request.user.student_profile
                if student.organization_id != organization.pk:
                    return Adult.objects.none()
                qs = qs.filter(
                    pk__in=relationships.filter(student=student).values("adult_id")
                )
            except:
                qs = Adult.objects.none()

        return self.apply_sorting(qs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        program_id = self.kwargs.get("program_id")
        if program_id:
            ctx["program"] = get_object_or_404(
                _for_request_organization(Program, self.request), pk=program_id
            )
        parents = list(ctx.get("parents") or ctx.get("object_list") or [])
        ctx["total_parents_count"] = len(parents)
        ctx["email_updates_count"] = sum(1 for p in parents if p.email_updates)
        return ctx


class MentorListView(LoginRequiredMixin, SortableListViewMixin, ListView):
    model = Adult
    template_name = "mentors/list.html"
    context_object_name = "mentors"

    sort_fields = {
        "name": (Lower("sort_first"), Lower("last_name")),
        "mentor_active": "mentor_active",
    }
    default_sort_field = "name"

    def apply_sorting(self, qs):
        # Always prepend -mentor_active to sorting if not already sorting by mentor_active
        sort = self.get_sort_field()
        qs = super().apply_sorting(qs)
        if sort != "mentor_active":
            qs = qs.order_by("-mentor_active", *qs.query.order_by)
        return qs

    def get_queryset(self):
        organization = getattr(self.request, "organization", None)
        if organization is None:
            return Adult.objects.none()
        from applications.models import Application

        qs = (
            Adult.objects.for_organization(organization)
            .filter(is_mentor=True)
            .select_related("organization", "user")
            .annotate(
                sort_first=Coalesce(
                    NullIf("preferred_first_name", Value("")), "legal_first_name"
                )
            )
            .annotate(
                onboarding_application_linked=Exists(
                    Application.objects.for_organization(organization).filter(
                        organization=organization,
                        applicant_type=Application.Type.MENTOR,
                        converted_mentor_adult_id=OuterRef("pk"),
                        converted_mentor_adult__organization=organization,
                    )
                ),
                onboarding_application_approved=Exists(
                    Application.objects.for_organization(organization).filter(
                        organization=organization,
                        applicant_type=Application.Type.MENTOR,
                        status__in=(
                            Application.Status.APPROVED,
                            Application.Status.APPROVED_SIGNED,
                            Application.Status.CONVERTED,
                        ),
                        converted_mentor_adult_id=OuterRef("pk"),
                        converted_mentor_adult__organization=organization,
                    )
                ),
                onboarding_approval_confirmed=Exists(
                    MentorOnboardingApprovalConfirmation.objects.for_organization(
                        organization
                    ).filter(
                        organization=organization,
                        adult_id=OuterRef("pk"),
                        adult__organization=organization,
                    )
                ),
            )
        )
        program_id = self.kwargs.get("program_id")
        if program_id:
            qs = qs.filter(students__enrollment__program_id=program_id).distinct()
        return self.apply_sorting(qs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        program_id = self.kwargs.get("program_id")
        if program_id:
            ctx["program"] = get_object_or_404(
                _for_request_organization(Program, self.request), pk=program_id
            )
        # Split the already-evaluated (and prefetched) list in Python.
        # Calling .filter() here would re-execute the whole list query and
        # its prefetches once per section.
        mentors = list(ctx.get("mentors") or ctx.get("object_list") or [])
        org = getattr(self.request, "organization", None)
        role = get_user_role(self.request.user, org=org)
        is_lead = role == "LeadMentor"
        ctx["role"] = role
        ctx["can_view_all_onboarding"] = is_lead
        visible_mentors = []
        for mentor in mentors:
            mentor.onboarding_visible = is_lead or (
                role == "Mentor" and mentor.user_id == self.request.user.pk
            )
            if mentor.onboarding_visible:
                visible_mentors.append(mentor)
        populate_mentor_onboarding_progress(visible_mentors, org)
        ctx["active_mentors"] = [m for m in mentors if m.mentor_active]
        ctx["inactive_mentors"] = [m for m in mentors if not m.mentor_active]
        ctx["active_mentors_count"] = len(ctx["active_mentors"])
        ctx["inactive_mentors_count"] = len(ctx["inactive_mentors"])
        if is_lead:
            ctx["bg_checks_needed_count"] = sum(
                1 for m in visible_mentors if m.onboarding_clearance_incomplete
            )
        return ctx


class AlumniListView(LoginRequiredMixin, SortableListViewMixin, ListView):
    model = Adult
    template_name = "alumni/list.html"
    context_object_name = "alumni"

    sort_fields = {
        "name": (Lower("sort_first"), Lower("last_name")),
        "email": Lower("personal_email"),
        "phone": "phone_number",
        "college": Lower("college"),
        "employer": Lower("employer"),
        "ok_to_contact": "ok_to_contact",
    }
    default_sort_field = "name"

    def get_queryset(self):
        organization = getattr(self.request, "organization", None)
        if organization is None:
            return Adult.objects.none()
        qs = (
            active_alumni(organization)
            .annotate(
                sort_first=Coalesce(
                    NullIf("preferred_first_name", Value("")), "legal_first_name"
                )
            )
            .prefetch_related("students__enrollment_set__program")
        )
        program_id = self.kwargs.get("program_id")
        if program_id:
            qs = qs.filter(students__enrollment__program_id=program_id).distinct()
        return self.apply_sorting(qs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        program_id = self.kwargs.get("program_id")
        if program_id:
            organization = getattr(self.request, "organization", None)
            if organization is None:
                raise Http404
            ctx["program"] = get_object_or_404(
                Program.objects.for_organization(organization), pk=program_id
            )
        alumni = list(ctx.get("alumni") or ctx.get("object_list") or [])
        ctx["total_alumni_count"] = len(alumni)
        ctx["ok_to_contact_count"] = sum(1 for a in alumni if a.ok_to_contact)
        return ctx


class AdultDetailView(
    DynamicPermissionMixin, SensitiveDataViewMixin, LoginRequiredMixin, DetailView
):
    model = Adult
    template_name = "adults/detail.html"
    context_object_name = "adult"
    section = "adult_info"

    def get(self, request, *args, **kwargs):
        organization = getattr(request, "organization", None)
        if (
            organization is not None
            and not request.user.is_superuser
            and get_user_role(request.user, org=organization) == "Mentor"
        ):
            try:
                allowed, retry_after = check_profile_rate_limit(
                    request.user.pk,
                    organization.pk,
                    profile_type="adult",
                    organization=organization,
                )
            except RateLimitCacheUnavailable:
                logging.getLogger(__name__).exception(
                    "Profile rate-limit cache unavailable "
                    "(user_id=%s, organization_id=%s)",
                    request.user.pk,
                    organization.pk,
                )
                return HttpResponse(
                    "Profile access is temporarily unavailable. Please try again shortly.",
                    status=503,
                )

            if not allowed:
                return rate_limited_response(
                    request,
                    retry_after,
                    return_url=reverse("adult_list"),
                    return_label="Back to the adult directory",
                    profile_access_limit=True,
                )

        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        from django.db.models import Prefetch

        organization = getattr(self.request, "organization", None)
        if organization is None:
            return Adult.objects.none()
        email_delivery_events = (
            EmailDeliveryEvent.objects.verified_for_organization(organization)
            .filter(
                resolved=False,
                event_type__in=[
                    EmailDeliveryEvent.EVENT_BOUNCED,
                    EmailDeliveryEvent.EVENT_COMPLAINT,
                ],
            )
            .select_related(
                "student", "adult", "application__program", "trusted_mapping"
            )
        )
        return (
            Adult.objects.for_organization(organization)
            .select_related("user", "organization")
            .prefetch_related(
                Prefetch(
                    "students",
                    queryset=Student.objects.for_organization(organization),
                ),
                Prefetch(
                    "adultstudentrelationship_set",
                    queryset=AdultStudentRelationship.objects.for_organization(
                        organization
                    ).filter(
                        adult__organization=organization,
                        student__organization=organization,
                    ),
                ),
                Prefetch(
                    "background_checks",
                    queryset=BackgroundCheck.objects.for_organization(organization)
                    .filter(
                        adult__organization=organization,
                        check_type__organization=organization,
                    )
                    .select_related("check_type"),
                ),
                Prefetch("email_delivery_events", queryset=email_delivery_events),
            )
        )

    def get_object(self, queryset=None):
        # Cache the fetched record: DynamicPermissionMixin's test_func calls
        # get_object() before DetailView.get() does it again.
        if getattr(self, "object", None) is None:
            self.object = super().get_object(queryset)
        return self.object

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        role = get_user_role(self.request.user, org=self.request.organization)
        ctx["role"] = role
        adult = ctx["adult"]
        is_lead = role == "LeadMentor"
        is_own_mentor = role == "Mentor" and adult.user_id == self.request.user.pk
        ctx["can_view_onboarding"] = bool(
            adult.is_mentor and (is_lead or is_own_mentor)
        )
        if ctx["can_view_onboarding"]:
            populate_mentor_onboarding_progress([adult], self.request.organization)
            for step in adult.onboarding_steps:
                step["can_update"] = is_lead or (
                    is_own_mentor
                    and step["kind"] == "custom"
                    and step.get("mentor_can_complete", False)
                )
                step["can_confirm_manually"] = bool(
                    is_lead
                    and step["kind"] == "application"
                    and step["can_confirm_manually"]
                )
        return ctx


class ParentCreateView(
    PassUserToFormMixin,
    LogFormSaveMixin,
    LoginRequiredMixin,
    TenantLeadMentorPermissionRequiredMixin,
    CreateView,
):
    model = Adult
    form_class = AdultForm
    template_name = "adults/form.html"
    permission_required = "programs.add_adult"

    def get_initial(self):
        initial = super().get_initial()
        return initial

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["back_url"] = self.request.META.get("HTTP_REFERER", "/")
        return ctx

    def form_valid(self, form):
        form.instance.organization = getattr(self.request, "organization", None)
        # Ensure adults created via this view are flagged as parents if the field was hidden
        if "is_parent" not in form.fields:
            form.instance.is_parent = True
        response = super().form_valid(form)
        messages.success(self.request, "Parent added successfully.")
        return response

    def get_success_url(self):
        # After creating a Parent, return to the Parents listing or the 'next' URL
        next_url = self.request.GET.get("next")
        safe_url = get_safe_url(self.request, next_url)
        if safe_url:
            return safe_url
        return reverse("parent_list")


class ParentUpdateView(
    AdultRoleWarningMixin,
    PassUserToFormMixin,
    SensitiveDataViewMixin,
    LogFormSaveMixin,
    LoginRequiredMixin,
    DynamicWritePermissionMixin,
    BackgroundChecksInlineMixin,
    UpdateView,
):
    model = Adult
    form_class = AdultForm
    template_name = "adults/form.html"
    permission_required = "programs.change_adult"
    section = "adult_info"
    background_checks_kwarg = "adult"

    def get_queryset(self):
        return _for_request_organization(Adult, self.request)

    def form_valid(self, form):
        response = super().form_valid(form)
        self.warn_about_role_gaps(form)
        return response

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["back_url"] = self.request.META.get("HTTP_REFERER", "/")
        return ctx

    def get_success_url(self):
        next_url = self.request.GET.get("next")
        safe_url = get_safe_url(self.request, next_url)
        if safe_url:
            return safe_url
        return reverse("parent_list")


class AdultCreateView(
    PassUserToFormMixin,
    LogFormSaveMixin,
    LoginRequiredMixin,
    TenantLeadMentorPermissionRequiredMixin,
    CreateView,
):
    model = Adult
    form_class = AdultForm
    template_name = "adults/form.html"
    permission_required = "programs.add_adult"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["back_url"] = self.request.META.get("HTTP_REFERER", "/")
        return ctx

    def form_valid(self, form):
        form.instance.organization = getattr(self.request, "organization", None)
        response = super().form_valid(form)
        messages.success(self.request, "Adult added successfully.")
        return response

    def get_success_url(self):
        next_url = self.request.GET.get("next")
        safe_url = get_safe_url(self.request, next_url)
        if safe_url:
            return safe_url
        return reverse("adult_list")


class AdultUpdateView(
    AdultRoleWarningMixin,
    PassUserToFormMixin,
    SensitiveDataViewMixin,
    LogFormSaveMixin,
    LoginRequiredMixin,
    DynamicWritePermissionMixin,
    BackgroundChecksInlineMixin,
    UpdateView,
):
    model = Adult
    form_class = AdultForm
    template_name = "adults/form.html"
    permission_required = "programs.change_adult"
    section = "adult_info"
    background_checks_kwarg = "adult"

    def get_queryset(self):
        return _for_request_organization(Adult, self.request)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["back_url"] = self.request.META.get("HTTP_REFERER", "/")
        ctx["RELATIONSHIP_CHOICES"] = RELATIONSHIP_CHOICES
        adult = self.object
        if adult and adult.pk:
            rels = {
                r.student_id: (r.relationship_to_student, r.specific_relationship or "")
                for r in AdultStudentRelationship.objects.for_organization(
                    self.request.organization
                )
                .filter(adult=adult, student__organization=self.request.organization)
                .select_related("student")
            }
            ctx["linked_students"] = [
                {
                    "student": s,
                    "rel": rels.get(s.pk, ("", ""))[0],
                    "specific_rel": rels.get(s.pk, ("", ""))[1],
                }
                for s in Student.objects.for_organization(self.request.organization)
                .filter(adults=adult)
                .select_related("school")
                .order_by("last_name", "preferred_first_name")
            ]
        return ctx

    def form_valid(self, form):
        response = super().form_valid(form)
        rel_map = {
            k[len("student_rel_") :]: v  # noqa: E203
            for k, v in self.request.POST.items()
            if k.startswith("student_rel_")
        }
        specific_map = {
            k[len("student_specific_rel_") :]: v  # noqa: E203
            for k, v in self.request.POST.items()
            if k.startswith("student_specific_rel_")
        }
        valid_keys = set(k for k, _ in RELATIONSHIP_CHOICES)
        organization = getattr(self.request, "organization", None)
        for sid_str, rel in rel_map.items():
            try:
                sid = int(sid_str)
            except (TypeError, ValueError):
                continue
            defaults = {}
            if rel in valid_keys:
                defaults["relationship_to_student"] = rel
            specific = specific_map.get(sid_str, "")
            if specific:
                defaults["specific_relationship"] = specific
            student = (
                Student.objects.for_organization(organization).filter(pk=sid).first()
            )
            if defaults and student is not None:
                AdultStudentRelationship.objects.update_or_create(
                    organization=organization,
                    adult=self.object,
                    student=student,
                    defaults=defaults,
                )
        messages.success(self.request, "Adult record saved successfully.")
        self.warn_about_role_gaps(form)
        return response

    def get_success_url(self):
        nxt = self.request.GET.get("next")
        safe_url = get_safe_url(self.request, nxt)
        if safe_url:
            return safe_url
        return reverse("adult_list")


class MentorCreateView(
    PassUserToFormMixin,
    LogFormSaveMixin,
    LoginRequiredMixin,
    TenantLeadMentorPermissionRequiredMixin,
    CreateView,
):
    model = Adult
    form_class = AdultForm
    template_name = "adults/form.html"
    permission_required = "programs.add_adult"

    def get_initial(self):
        ini = super().get_initial()
        return ini

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["back_url"] = self.request.META.get("HTTP_REFERER", "/")
        return ctx

    def form_valid(self, form):
        form.instance.organization = getattr(self.request, "organization", None)
        # Ensure adults created via this view are flagged as mentors if the field was hidden
        if "is_mentor" not in form.fields:
            form.instance.is_mentor = True
        return super().form_valid(form)

    def get_success_url(self):
        next_url = self.request.GET.get("next")
        safe_url = get_safe_url(self.request, next_url)
        if safe_url:
            return safe_url
        return reverse("mentor_list")


class MentorUpdateView(
    AdultRoleWarningMixin,
    PassUserToFormMixin,
    SensitiveDataViewMixin,
    LogFormSaveMixin,
    LoginRequiredMixin,
    DynamicWritePermissionMixin,
    BackgroundChecksInlineMixin,
    UpdateView,
):
    model = Adult
    form_class = AdultForm
    template_name = "adults/form.html"
    permission_required = "programs.change_adult"
    section = "adult_info"
    background_checks_kwarg = "adult"

    def get_queryset(self):
        return _for_request_organization(Adult, self.request)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["back_url"] = self.request.META.get("HTTP_REFERER", "/")
        ctx["RELATIONSHIP_CHOICES"] = RELATIONSHIP_CHOICES
        adult = self.object
        if adult and adult.pk:
            organization = getattr(self.request, "organization", None)
            relationships = list(
                AdultStudentRelationship.objects.for_organization(organization)
                .filter(
                    adult=adult,
                    adult__organization=organization,
                    student__organization=organization,
                )
                .select_related("student")
                .order_by("student__last_name", "student__preferred_first_name")
            )
            rels = {
                relationship.student_id: (
                    relationship.relationship_to_student,
                    relationship.specific_relationship or "",
                )
                for relationship in relationships
            }
            ctx["linked_students"] = [
                {
                    "student": relationship.student,
                    "rel": rels.get(relationship.student_id, ("", ""))[0],
                    "specific_rel": rels.get(relationship.student_id, ("", ""))[1],
                }
                for relationship in relationships
            ]
        return ctx

    def form_valid(self, form):
        response = super().form_valid(form)
        rel_map = {
            k[len("student_rel_") :]: v  # noqa: E203
            for k, v in self.request.POST.items()
            if k.startswith("student_rel_")
        }
        specific_map = {
            k[len("student_specific_rel_") :]: v  # noqa: E203
            for k, v in self.request.POST.items()
            if k.startswith("student_specific_rel_")
        }
        valid_keys = set(k for k, _ in RELATIONSHIP_CHOICES)
        organization = getattr(self.request, "organization", None)
        if organization is None:
            return response
        posted_student_ids = set()
        for sid_str in rel_map:
            try:
                posted_student_ids.add(int(sid_str))
            except (TypeError, ValueError):
                continue
        valid_student_ids = set(
            Student.objects.for_organization(organization)
            .filter(pk__in=posted_student_ids)
            .values_list("pk", flat=True)
        )
        foreign_relationship_student_ids = set(
            AdultStudentRelationship.objects.filter(
                adult=self.object,
                student_id__in=valid_student_ids,
            )
            .exclude(organization=organization)
            .values_list("student_id", flat=True)
        )
        for sid_str, rel in rel_map.items():
            try:
                sid = int(sid_str)
            except (TypeError, ValueError):
                continue
            if sid not in valid_student_ids or sid in foreign_relationship_student_ids:
                continue
            defaults = {}
            if rel in valid_keys:
                defaults["relationship_to_student"] = rel
            specific = specific_map.get(sid_str, "")
            if specific:
                defaults["specific_relationship"] = specific
            if defaults:
                AdultStudentRelationship.objects.update_or_create(
                    organization=organization,
                    adult=self.object,
                    student_id=sid,
                    defaults=defaults,
                )
        messages.success(self.request, "Adult record saved successfully.")
        self.warn_about_role_gaps(form)
        return response

    def get_success_url(self):
        next_url = self.request.GET.get("next")
        safe_url = get_safe_url(self.request, next_url)
        if safe_url:
            return safe_url
        return reverse("mentor_list")


class ParentMergeView(RecordMergePreviewMixin, LeadMentorRequiredMixin, FormView):
    """Merge two parent/adult records that represent the same person.

    The ``keep`` parent survives. Missing fields are filled from the ``source``
    parent, all student relationships are transferred, and the source is deleted.
    Choosing the records shows a preview; the merge runs only once confirmed.
    """

    form_class = ParentMergeForm
    template_name = "parents/merge.html"
    success_url = reverse_lazy("parent_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = getattr(self.request, "organization", None)
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from django.db.models import Prefetch

        organization = getattr(self.request, "organization", None)
        if organization is None:
            parents = Adult.objects.none()
            students = Student.objects.none()
            relationships = AdultStudentRelationship.objects.none()
        else:
            parents = active_parents(organization)
            enrollments = (
                Enrollment.objects.for_organization(organization)
                .filter(
                    student__organization=organization,
                    program__organization=organization,
                )
                .select_related("program")
            )
            students = (
                Student.objects.for_organization(organization)
                .filter(
                    adultstudentrelationship__organization=organization,
                    adultstudentrelationship__adult__organization=organization,
                )
                .distinct()
                .prefetch_related(Prefetch("enrollment_set", queryset=enrollments))
            )
            relationships = AdultStudentRelationship.objects.for_organization(
                organization
            ).filter(
                adult__organization=organization,
                student__organization=organization,
            )
        context["parents"] = list(
            parents.annotate(
                sort_first=Coalesce(
                    NullIf("preferred_first_name", Value("")), "legal_first_name"
                )
            )
            .order_by(Lower("sort_first"), Lower("last_name"))
            .prefetch_related(
                Prefetch("students", queryset=students.select_related("school")),
                Prefetch("adultstudentrelationship_set", queryset=relationships),
            )
        )
        return context

    def merge_preview_details(self, record):
        organization = getattr(self.request, "organization", None)
        roles = [
            label
            for flag, label in (("is_parent", "Parent"), ("is_mentor", "Mentor"))
            if getattr(record, flag, False)
        ]
        students = [
            rel.student.display_name
            for rel in AdultStudentRelationship.objects.for_organization(organization)
            .filter(adult=record, student__organization=organization)
            .select_related("student")
            .order_by("student__last_name", "pk")
        ]
        return [
            ("Roles", ", ".join(roles)),
            ("Personal email", record.personal_email),
            ("Organization email", record.org_email),
            ("Phone", record.phone_number),
            ("Students", ", ".join(students)),
            ("Login account", "Yes" if record.user_id else "No"),
        ]

    def form_valid(self, form):
        keep = form.cleaned_data["keep"]
        source = form.cleaned_data["source"]
        if not form.cleaned_data["confirmed"]:
            return self.render_merge_preview(form, keep, source)

        try:
            meta = perform_parent_merge(
                keep, source, expected_revisions=form.expected_revisions
            )
        except ValidationError as exc:
            refusal = self.handle_merge_refusal(form, exc)
            if refusal is not None:
                return refusal
            form.add_error(
                None,
                "These records have inconsistent organization data and cannot be merged.",
            )
            return self.form_invalid(form)

        from audit.events import AuditEvent
        from audit.service import log_event

        log_event(
            request=self.request,
            event=AuditEvent.RECORDS_MERGED,
            resource=keep,
            notes=(
                f'Parent "{meta["source_name"]}" (pk={meta["source_pk"]}) merged into '
                f'"{meta["keep_name"]}" (pk={meta["keep_pk"]}). All student relationships '
                f"were transferred."
                + (
                    " The merged record's login account moved to the kept record."
                    if meta["login_moved"]
                    else ""
                )
            ),
        )

        messages.success(
            self.request,
            f'Merged "{meta["source_name"]}" into "{meta["keep_name"]}". '
            f"All student relationships were transferred.",
        )
        return super().form_valid(form)


class AdultPhotoView(LoginRequiredMixin, View):
    """Serve an adult photo only to an active member of its organization."""

    def get(self, request, pk):
        organization = getattr(request, "organization", None)
        if organization is None:
            raise Http404

        adult = get_object_or_404(
            Adult.objects.for_organization(organization).exclude(photo=""),
            pk=pk,
        )
        if (
            not request.user.is_superuser
            and not UserOrganizationMembership.objects.filter(
                user=request.user,
                organization=organization,
                is_active=True,
            ).exists()
        ):
            raise Http404

        filename = os.path.basename(adult.photo.name)
        content_type, _ = mimetypes.guess_type(filename)
        if content_type not in {
            "image/bmp",
            "image/gif",
            "image/jpeg",
            "image/png",
            "image/tiff",
            "image/webp",
        }:
            content_type = "application/octet-stream"
        response = FileResponse(adult.photo.open("rb"), content_type=content_type)
        response["Content-Disposition"] = content_disposition_header(
            content_type.startswith("image/"), filename
        )
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, no-store"
        return response
