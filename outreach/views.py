from datetime import date, time

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.db import transaction
from django.db.models import Count, Prefetch
from django.db.models.functions import Coalesce
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import localize
from django.views.generic import CreateView, DeleteView, ListView, UpdateView, View

from audit.mixins import AuditedDeleteMixin
from audit.service import log_deletion
from outreach.forms import (
    OutreachEventForm,
    OutreachLocationForm,
    OutreachManageMentorSignupsForm,
    OutreachManageSignupsForm,
    OutreachSetTimesForm,
    OutreachShiftFormSet,
)
from outreach.models import (
    OutreachEvent,
    OutreachLocation,
    OutreachMentorSignup,
    OutreachShift,
    OutreachSignup,
)
from outreach.utils import (
    can_operate_checkin,
    can_view_checkin,
    compute_outreach_stats,
    get_attendance_overlap_hours_by_student,
)
from programs.models import Program, Student
from programs.permission_views import (
    LeadMentorRequiredMixin,
    can_user_delete,
    can_user_read,
    can_user_write,
    get_user_role,
    user_is_mentor_or_lead,
)
from programs.views.mixins import (
    DynamicReadPermissionMixin,
    DynamicWritePermissionMixin,
)


class OutreachProgramMixin:
    def dispatch(self, request, *args, **kwargs):
        org = getattr(request, "organization", None)
        self.program = get_object_or_404(
            Program.objects.for_organization(org), pk=kwargs.get("program_id")
        )
        if not self.program.features.filter(key="outreach").exists():
            raise Http404("Outreach is not enabled for this program.")
        return super().dispatch(request, *args, **kwargs)

    def get_shift_queryset(self):
        org = getattr(self.request, "organization", None)
        shifts = OutreachShift.objects.for_organization(org).filter(
            event__program=self.program
        )
        if org is not None:
            shifts = shifts.filter(event__organization=org)
        return shifts

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["program"] = self.program
        return context

    def get_success_url(self):
        return reverse("outreach:event_list", kwargs={"program_id": self.program.id})


class OutreachLocationAccessMixin(UserPassesTestMixin):
    """Saved-location list is curated by mentors and Lead Mentors.

    Students may pick from the saved list in the event form (and are shown a
    manual entry fallback), but only organizers manage the list itself.
    """

    def test_func(self):
        return user_is_mentor_or_lead(self.request.user, org=self.request.organization)

    def handle_no_permission(self):
        if self.request.user.is_authenticated:
            messages.error(
                self.request,
                "Only mentors and Lead Mentors can manage outreach locations.",
            )
            return redirect("home")
        return super().handle_no_permission()


class OutreachLocationPickerMixin:
    """Context helpers for the event form's saved-location picker.

    Adds ``can_add_location`` (whether the "add a new saved location" modal
    is offered) and ``locations_data`` (a JSON list used by the template's
    JavaScript to auto-fill the name/address inputs).
    """

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = getattr(self.request, "organization", None)
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["can_add_location"] = user_is_mentor_or_lead(
            self.request.user, org=self.request.organization
        )
        context["locations_data"] = list(
            OutreachLocation.objects.for_organization(
                getattr(self.request, "organization", None)
            )
            .order_by("name")
            .values("id", "name", "address")
        )
        context["location_create_url"] = reverse(
            "outreach:location_create", kwargs={"program_id": self.program.id}
        )
        return context


class OutreachLocationListView(
    LoginRequiredMixin, OutreachProgramMixin, OutreachLocationAccessMixin, ListView
):
    """Org-wide list of saved outreach locations (mentor/Lead Mentor managed)."""

    model = OutreachLocation
    template_name = "outreach/location_list.html"
    context_object_name = "locations"

    def get_queryset(self):
        return OutreachLocation.objects.for_organization(
            getattr(self.request, "organization", None)
        ).order_by("name")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Saved Locations"
        return context


class OutreachLocationCreateView(
    LoginRequiredMixin,
    OutreachProgramMixin,
    OutreachLocationAccessMixin,
    CreateView,
):
    model = OutreachLocation
    form_class = OutreachLocationForm
    template_name = "outreach/location_form.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Add Location"
        return context

    def form_valid(self, form):
        form.instance.organization = (
            getattr(self.request, "organization", None) or self.program.organization
        )
        if self.request.headers.get("X-Requested-With") == "XMLHttpRequest":
            location = form.save()
            return JsonResponse(
                {
                    "ok": True,
                    "id": location.pk,
                    "name": location.name,
                    "address": location.address,
                }
            )
        messages.success(self.request, f"Location '{form.instance.name}' added.")
        return super().form_valid(form)

    def form_invalid(self, form):
        if self.request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"ok": False, "errors": form.errors}, status=400)
        return super().form_invalid(form)

    def get_success_url(self):
        return reverse("outreach:location_list", kwargs={"program_id": self.program.id})


class OutreachLocationUpdateView(
    LoginRequiredMixin,
    OutreachProgramMixin,
    OutreachLocationAccessMixin,
    UpdateView,
):
    model = OutreachLocation
    form_class = OutreachLocationForm
    template_name = "outreach/location_form.html"

    def get_queryset(self):
        return OutreachLocation.objects.for_organization(
            getattr(self.request, "organization", None)
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Edit Location"
        return context

    def form_valid(self, form):
        messages.success(self.request, f"Location '{form.instance.name}' updated.")
        return super().form_valid(form)

    def get_success_url(self):
        return reverse("outreach:location_list", kwargs={"program_id": self.program.id})


class OutreachLocationDeleteView(
    LoginRequiredMixin,
    OutreachProgramMixin,
    OutreachLocationAccessMixin,
    AuditedDeleteMixin,
    DeleteView,
):
    model = OutreachLocation
    template_name = "outreach/location_confirm_delete.html"

    def get_queryset(self):
        return OutreachLocation.objects.for_organization(
            getattr(self.request, "organization", None)
        )

    def audit_snapshot(self, obj):
        return {"name": obj.name, "address": obj.address}

    def form_valid(self, form):
        name = self.object.name
        messages.success(self.request, f"Location '{name}' deleted.")
        return super().form_valid(form)

    def get_success_url(self):
        return reverse("outreach:location_list", kwargs={"program_id": self.program.id})


def compute_needs_support_counts(upcoming_events):
    """Count upcoming events still needing a champion, helper, or mentor.

    Each event is counted at most once per role. A shift needs a champion
    when it is under its champion cap, a helper when under its helper cap,
    and a mentor when no mentors have signed up.
    """
    needs_champions = 0
    needs_helpers = 0
    needs_mentors = 0
    for event in upcoming_events:
        event_needs_champion = False
        event_needs_helper = False
        event_needs_mentor = False
        for shift in event.ordered_shifts:
            signups = list(shift.signups.all())
            n_champions = sum(1 for s in signups if s.role == OutreachSignup.CHAMPION)
            n_helpers = sum(1 for s in signups if s.role == OutreachSignup.HELPER)
            n_mentors = len(list(shift.mentor_signups.all()))
            if n_champions < shift.max_champions:
                event_needs_champion = True
            if n_helpers < shift.max_helpers:
                event_needs_helper = True
            if n_mentors == 0:
                event_needs_mentor = True
        needs_champions += int(event_needs_champion)
        needs_helpers += int(event_needs_helper)
        needs_mentors += int(event_needs_mentor)
    return needs_champions, needs_helpers, needs_mentors


class OutreachEventListView(
    LoginRequiredMixin, OutreachProgramMixin, DynamicReadPermissionMixin, ListView
):
    model = OutreachEvent
    template_name = "outreach/event_list.html"
    context_object_name = "events"
    section = "outreach"

    def get_queryset(self):
        org = getattr(self.request, "organization", None)
        return (
            OutreachEvent.objects.for_organization(org)
            .filter(program=self.program, organization=org)
            .prefetch_related(
                Prefetch(
                    "shifts",
                    queryset=OutreachShift.objects.for_organization(org)
                    .filter(event__organization=org)
                    .only(
                        "id",
                        "organization_id",
                        "event_id",
                        "date",
                        "start_time",
                        "end_time",
                        "max_champions",
                        "max_helpers",
                    ),
                )
            )
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        org = getattr(self.request, "organization", None)
        role = get_user_role(user, org=org)
        events = sorted(
            list(context["events"]),
            key=lambda event: (
                event.start_date or date.max,
                event.start_time or time.max,
            ),
        )
        upcoming_events = [event for event in events if not event.is_past]
        past_events = [event for event in events if event.is_past]
        past_events.sort(
            key=lambda event: (
                event.start_date or date.min,
                event.start_time or time.max,
            ),
            reverse=True,
        )
        context.update(
            {
                "events": events,
                "user_role": role,
                "upcoming_events": upcoming_events,
                "past_events": past_events,
                "upcoming_count": len(upcoming_events),
                "past_count": len(past_events),
                "can_add": can_user_write(user, "outreach", org=org),
                "viewer_is_mentor": user_is_mentor_or_lead(user, org=org),
            }
        )

        if role in ("Mentor", "LeadMentor"):
            shift_ids = [
                shift.pk for event in upcoming_events for shift in event.ordered_shifts
            ]
            signup_counts = {
                (row["shift_id"], row["role"]): row["count"]
                for row in (
                    OutreachSignup.objects.for_organization(org)
                    .filter(
                        shift_id__in=shift_ids,
                        shift__organization=org,
                        shift__event__organization=org,
                        student__organization=org,
                    )
                    .values("shift_id", "role")
                    .annotate(count=Count("pk"))
                )
            }
            mentor_counts = {
                row["shift_id"]: row["count"]
                for row in (
                    OutreachMentorSignup.objects.for_organization(org)
                    .filter(
                        shift_id__in=shift_ids,
                        shift__organization=org,
                        shift__event__organization=org,
                        adult__organization=org,
                    )
                    .values("shift_id")
                    .annotate(count=Count("pk"))
                )
            }
            needs_champions = needs_helpers = needs_mentors = 0
            for event in upcoming_events:
                event_needs_champion = event_needs_helper = event_needs_mentor = False
                for shift in event.ordered_shifts:
                    if (
                        signup_counts.get((shift.pk, OutreachSignup.CHAMPION), 0)
                        < shift.max_champions
                    ):
                        event_needs_champion = True
                    if (
                        signup_counts.get((shift.pk, OutreachSignup.HELPER), 0)
                        < shift.max_helpers
                    ):
                        event_needs_helper = True
                    if mentor_counts.get(shift.pk, 0) == 0:
                        event_needs_mentor = True
                needs_champions += int(event_needs_champion)
                needs_helpers += int(event_needs_helper)
                needs_mentors += int(event_needs_mentor)
            context["needs_champions_events"] = needs_champions
            context["needs_helpers_events"] = needs_helpers
            context["needs_mentors_events"] = needs_mentors

        if role == "Student":
            try:
                student = user.student_profile
                student_signups = list(
                    OutreachSignup.objects.for_organization(org)
                    .filter(
                        student=student,
                        student__organization=org,
                        shift__organization=org,
                        shift__event__organization=org,
                        shift__event__program=self.program,
                    )
                    .select_related("shift", "shift__event")
                )
            except AttributeError:
                student_signups = []
            signup_event_ids = {signup.shift.event_id for signup in student_signups}
            context["my_events"] = [
                event for event in upcoming_events if event.pk in signup_event_ids
            ]
            context["other_events"] = [
                event for event in upcoming_events if event.pk not in signup_event_ids
            ]
            context["student_signup_shift_ids"] = {
                signup.shift_id for signup in student_signups
            }
            context["student_signup_roles"] = {
                signup.shift_id: signup.role for signup in student_signups
            }
            context["student_champion_event_ids"] = {
                signup.shift.event_id
                for signup in student_signups
                if signup.role == OutreachSignup.CHAMPION
            }
            context["student_signup_event_ids"] = signup_event_ids
            context["past_events"] = [
                event for event in past_events if event.pk in signup_event_ids
            ] + [event for event in past_events if event.pk not in signup_event_ids]
            context.update(compute_outreach_stats(student_signups))
        return context


class OutreachEventDetailView(
    LoginRequiredMixin, OutreachProgramMixin, DynamicReadPermissionMixin, ListView
):
    model = OutreachEvent
    template_name = "outreach/event_detail.html"
    context_object_name = "events"
    section = "outreach"

    def get_queryset(self):
        org = getattr(self.request, "organization", None)
        signups = OutreachSignup.objects.for_organization(org)
        mentor_signups = OutreachMentorSignup.objects.for_organization(org)
        if org is not None:
            signups = signups.filter(student__organization=org)
            mentor_signups = mentor_signups.filter(adult__organization=org)
        queryset = (
            OutreachEvent.objects.for_organization(org)
            .filter(
                program=self.program,
                organization=org,
                pk=self.kwargs["pk"],
            )
            .prefetch_related(
                Prefetch(
                    "shifts",
                    queryset=OutreachShift.objects.for_organization(org)
                    .filter(event__organization=org)
                    .prefetch_related(
                        Prefetch(
                            "signups",
                            queryset=signups.select_related("student"),
                        ),
                        Prefetch(
                            "mentor_signups",
                            queryset=mentor_signups.select_related("adult"),
                        ),
                    ),
                )
            )
        )
        return [get_object_or_404(queryset)]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        org = getattr(self.request, "organization", None)
        role = get_user_role(user, org=org)
        context["user_role"] = role

        events = sorted(
            list(context["events"]),
            key=lambda event: (
                event.start_date or date.max,
                event.start_time or time.max,
            ),
        )
        context["events"] = events
        context["event_detail"] = True
        context["detail_event"] = events[0]
        event_ids = [event.pk for event in events]

        upcoming_events = [e for e in events if not e.is_past]
        past_events = [e for e in events if e.is_past]
        past_events.sort(key=lambda e: (e.start_date, e.start_time), reverse=True)

        context["upcoming_events"] = upcoming_events
        context["past_events"] = past_events
        context["upcoming_count"] = len(upcoming_events)
        context["past_count"] = len(past_events)

        if role in ("Mentor", "LeadMentor"):
            # "Needs Support" KPI: how many upcoming events still need a
            # champion, helper, or mentor so understaffed outreach is easy
            # to spot.
            (
                context["needs_champions_events"],
                context["needs_helpers_events"],
                context["needs_mentors_events"],
            ) = compute_needs_support_counts(upcoming_events)

        if role == "Student":
            try:
                student = user.student_profile

                # Get student signups for this program, keyed by shift since a
                # student signs up for individual shifts, not whole events.
                student_signups = list(
                    OutreachSignup.objects.for_organization(org)
                    .filter(
                        student=student,
                        student__organization=org,
                        shift__organization=org,
                        shift__event__organization=org,
                        shift__event__program=self.program,
                        shift__event_id__in=event_ids,
                    )
                    .select_related("shift", "shift__event")
                )

                student_signup_event_ids = {s.shift.event_id for s in student_signups}

                context["my_events"] = [
                    e for e in upcoming_events if e.id in student_signup_event_ids
                ]
                context["other_events"] = [
                    e for e in upcoming_events if e.id not in student_signup_event_ids
                ]

                context["student_signup_shift_ids"] = {
                    s.shift_id for s in student_signups
                }
                context["student_signup_roles"] = {
                    s.shift_id: s.role for s in student_signups
                }
                context["student_champion_event_ids"] = {
                    s.shift.event_id
                    for s in student_signups
                    if s.role == OutreachSignup.CHAMPION
                }
                context["student_signup_event_ids"] = student_signup_event_ids

                participated_past = [
                    e for e in past_events if e.id in student_signup_event_ids
                ]
                other_past = [
                    e for e in past_events if e.id not in student_signup_event_ids
                ]
                context["past_events"] = participated_past + other_past

                # Add outreach stats, credited based on the specific shift
                # signed up for (not the whole event's duration).
                context.update(compute_outreach_stats(student_signups))
            except AttributeError:
                pass

        context["can_add"] = can_user_write(user, "outreach", org=org)

        # Shifts the viewer may operate the check-in/out station for.
        can_checkin_shift_ids = set()
        for event in events:
            for shift in event.ordered_shifts:
                if can_operate_checkin(user, shift, organization=org):
                    can_checkin_shift_ids.add(shift.pk)
        context["can_checkin_shift_ids"] = can_checkin_shift_ids

        # Mentor support signups: any mentor (or lead mentor) may volunteer
        # for a shift; there is no capacity limit.
        context["viewer_is_mentor"] = user_is_mentor_or_lead(user, org=org)
        context["mentor_signup_shift_ids"] = set()
        try:
            context["mentor_signup_shift_ids"] = set(
                OutreachMentorSignup.objects.for_organization(org)
                .filter(
                    adult=user.adult_profile,
                    adult__organization=org,
                    shift__organization=org,
                    shift__event__program=self.program,
                    shift__event__organization=org,
                    shift__event_id__in=event_ids,
                )
                .values_list("shift_id", flat=True)
            )
        except AttributeError:
            pass

        return context


class OutreachShiftFormSetMixin:
    """Adds inline ``OutreachShift`` formset handling to event create/update views.

    Requires at least one valid shift to save the event.
    """

    def get_shift_queryset(self):
        organization = getattr(self.request, "organization", None)
        if organization is None or self.object is None:
            return OutreachShift.objects.none()
        return OutreachShift.objects.for_organization(organization).filter(
            event=self.object,
            event__organization=organization,
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.request.method == "POST":
            context["shift_formset"] = OutreachShiftFormSet(
                self.request.POST,
                instance=self.object,
                prefix="shifts",
                queryset=self.get_shift_queryset(),
            )
        else:
            context["shift_formset"] = OutreachShiftFormSet(
                instance=self.object,
                prefix="shifts",
                queryset=self.get_shift_queryset(),
            )
        return context

    def form_valid(self, form):
        context = self.get_context_data(form=form)
        shift_formset = context["shift_formset"]
        if not shift_formset.is_valid():
            return self.render_to_response(context)
        with transaction.atomic():
            form.instance.organization = (
                getattr(self.request, "organization", None) or self.program.organization
            )
            response = super().form_valid(form)
            shift_formset.instance = self.object
            for shift_form in shift_formset.forms:
                if shift_form.instance.pk is None:
                    shift_form.instance.organization = self.object.organization
            shift_formset.save()
        return response


class OutreachEventCreateView(
    LoginRequiredMixin,
    OutreachProgramMixin,
    DynamicWritePermissionMixin,
    OutreachShiftFormSetMixin,
    OutreachLocationPickerMixin,
    CreateView,
):
    model = OutreachEvent
    form_class = OutreachEventForm
    template_name = "outreach/event_form.html"
    section = "outreach"

    def form_valid(self, form):
        form.instance.program = self.program
        form.instance.organization = (
            getattr(self.request, "organization", None) or self.program.organization
        )
        response = super().form_valid(form)
        if self.object is None:
            return response
        user = self.request.user
        role = get_user_role(user, org=getattr(self.request, "organization", None))
        if role == "Student":
            try:
                student = user.student_profile
                first_shift = self.object.first_shift
                if student.organization_id == self.object.organization_id:
                    signup = OutreachSignup.objects.create(
                        organization=self.object.organization,
                        student=student,
                        shift=first_shift,
                        role=OutreachSignup.CHAMPION,
                    )
                else:
                    messages.warning(
                        self.request,
                        "Event created, but your student profile belongs to another organization.",
                    )
                    return response
                from outreach.services import notify_outreach_signup

                notify_outreach_signup(signup)
                messages.success(
                    self.request,
                    "Event created and you have been signed up as a champion for the first shift!",
                )
            except AttributeError:
                messages.warning(
                    self.request,
                    "Event created, but we couldn't find your student profile to sign you up as a champion.",
                )
        else:
            messages.success(self.request, "Event created successfully.")
        return response


class OutreachEventUpdateView(
    LoginRequiredMixin,
    OutreachProgramMixin,
    DynamicWritePermissionMixin,
    OutreachShiftFormSetMixin,
    OutreachLocationPickerMixin,
    UpdateView,
):
    model = OutreachEvent
    form_class = OutreachEventForm
    template_name = "outreach/event_form.html"
    section = "outreach"

    def get_queryset(self):
        return OutreachEvent.objects.for_organization(
            getattr(self.request, "organization", None)
        ).filter(program=self.program)


class OutreachEventDeleteView(
    LoginRequiredMixin, OutreachProgramMixin, AuditedDeleteMixin, DeleteView
):
    model = OutreachEvent
    template_name = "outreach/event_confirm_delete.html"

    def get_queryset(self):
        return OutreachEvent.objects.for_organization(
            getattr(self.request, "organization", None)
        ).filter(program=self.program)

    def audit_snapshot(self, obj):
        return {"name": obj.name, "program_id": obj.program_id}

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            event = get_object_or_404(
                self.get_queryset().select_for_update(), pk=kwargs.get("pk")
            )
            shifts = list(OutreachShift.objects.select_for_update().filter(event=event))
            shift_ids = [shift.pk for shift in shifts]
            signups = list(
                OutreachSignup.objects.select_for_update().filter(
                    shift_id__in=shift_ids
                )
            )
            mentor_signups = list(
                OutreachMentorSignup.objects.select_for_update().filter(
                    shift_id__in=shift_ids
                )
            )
            has_foreign_records = any(
                row.organization_id != event.organization_id
                for row in [*shifts, *signups, *mentor_signups]
            )
            if has_foreign_records:
                messages.error(
                    request,
                    "This event cannot be deleted because related records need review.",
                )
                return redirect("outreach:event_list", program_id=self.program.id)

            self.object = event
            return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        from outreach.services import notify_outreach_event_deleted

        event = self.get_object()
        notify_outreach_event_deleted(event)
        messages.success(self.request, f"Event '{event.name}' deleted.")
        return super().form_valid(form)

    def dispatch(self, request, *args, **kwargs):
        # Initialize program via mixin logic first
        org = getattr(request, "organization", None)
        self.program = get_object_or_404(
            Program.objects.for_organization(org), pk=kwargs.get("program_id")
        )
        if not self.program.features.filter(key="outreach").exists():
            raise Http404("Outreach is not enabled for this program.")

        obj = get_object_or_404(self.get_queryset(), pk=kwargs.get("pk"))
        if not can_user_delete(request.user, "outreach", obj, org=org):
            messages.error(request, "You do not have permission to delete this event.")
            return redirect("outreach:event_list", program_id=self.program.id)
        return super(OutreachProgramMixin, self).dispatch(request, *args, **kwargs)


class OutreachShiftSignupView(LoginRequiredMixin, OutreachProgramMixin, View):
    def post(self, request, program_id, shift_pk):
        shift = get_object_or_404(self.get_shift_queryset(), pk=shift_pk)
        if shift.is_past:
            messages.error(request, "This shift has ended. You can no longer sign up.")
            return redirect("outreach:event_list", program_id=self.program.id)
        role = request.POST.get("role")

        if role not in [OutreachSignup.CHAMPION, OutreachSignup.HELPER]:
            messages.error(request, "Invalid role.")
            return redirect("outreach:event_list", program_id=self.program.id)

        try:
            student = request.user.student_profile
        except AttributeError:
            messages.error(request, "Only students can sign up for shifts.")
            return redirect("outreach:event_list", program_id=self.program.id)

        if student.organization_id != shift.organization_id:
            messages.error(
                request, "You can't sign up for another organization's shift."
            )
            return redirect("outreach:event_list", program_id=self.program.id)

        has_overlap = OutreachSignup.overlapping_signups_for(student, shift).exists()
        overlap_confirmed = request.POST.get("confirm_overlap") == "1"
        if has_overlap and not overlap_confirmed:
            return render(
                request,
                "outreach/confirm_overlap.html",
                {"program": self.program, "shift": shift, "role": role},
            )

        signup = OutreachSignup(
            organization=shift.organization,
            student=student,
            shift=shift,
            role=role,
        )
        if has_overlap and overlap_confirmed:
            signup._overlap_confirmed = True
        try:
            signup.clean()
            signup.save()
            from outreach.services import notify_outreach_signup

            notify_outreach_signup(signup)
            messages.success(request, f"Successfully signed up as a {role}!")
        except Exception as e:
            messages.error(request, str(e))

        return redirect("outreach:event_list", program_id=self.program.id)


class OutreachShiftCancelView(LoginRequiredMixin, OutreachProgramMixin, View):
    def post(self, request, program_id, shift_pk):
        shift = get_object_or_404(self.get_shift_queryset(), pk=shift_pk)
        if shift.is_past:
            messages.error(request, "This shift has ended. You can no longer cancel.")
            return redirect("outreach:event_list", program_id=self.program.id)
        try:
            student = request.user.student_profile
            signup = OutreachSignup.objects.for_organization(shift.organization).get(
                student=student, shift=shift
            )
            log_deletion(
                resource=signup,
                request=request,
                before={
                    "student": str(student),
                    "shift": f"{shift.event.name} ({shift.date})",
                    "role": signup.role,
                },
                notes=f"Outreach signup cancelled for shift on {shift.date}.",
            )
            signup.delete()
            messages.success(request, "Signup cancelled.")
        except OutreachSignup.DoesNotExist:
            messages.error(request, "You are not signed up for this shift.")
        except AttributeError:
            messages.error(request, "Only students can cancel signups.")

        return redirect("outreach:event_list", program_id=self.program.id)


class OutreachShiftMentorSignupView(LoginRequiredMixin, OutreachProgramMixin, View):
    """Let a mentor volunteer to support a specific shift.

    There is no capacity limit for mentor support signups.
    """

    def post(self, request, program_id, shift_pk):
        shift = get_object_or_404(self.get_shift_queryset(), pk=shift_pk)
        if shift.is_past:
            messages.error(request, "This shift has ended. You can no longer sign up.")
            return redirect("outreach:event_list", program_id=self.program.id)
        if not user_is_mentor_or_lead(request.user, org=request.organization):
            messages.error(
                request, "Only mentors can sign up to support outreach shifts."
            )
            return redirect("outreach:event_list", program_id=self.program.id)

        try:
            adult = request.user.adult_profile
        except AttributeError:
            messages.error(
                request,
                "We couldn't find your mentor profile to sign you up. "
                "Please contact a Lead Mentor.",
            )
            return redirect("outreach:event_list", program_id=self.program.id)

        if adult.organization_id != shift.organization_id:
            messages.error(
                request, "You can't sign up for another organization's shift."
            )
            return redirect("outreach:event_list", program_id=self.program.id)

        signup, created = OutreachMentorSignup.objects.get_or_create(
            adult=adult,
            shift=shift,
            defaults={"organization": shift.organization},
        )
        if created:
            from outreach.services import notify_mentor_outreach_signup

            notify_mentor_outreach_signup(signup)
            messages.success(
                request,
                f"Thanks! You are signed up to support {shift.event.name} on {localize(shift.date)}.",
            )
        else:
            messages.info(
                request,
                f"You are already signed up to support {shift.event.name} on {localize(shift.date)}.",
            )

        return redirect("outreach:event_list", program_id=self.program.id)


class OutreachShiftMentorCancelView(LoginRequiredMixin, OutreachProgramMixin, View):
    def post(self, request, program_id, shift_pk):
        shift = get_object_or_404(self.get_shift_queryset(), pk=shift_pk)
        if shift.is_past:
            messages.error(request, "This shift has ended. You can no longer cancel.")
            return redirect("outreach:event_list", program_id=self.program.id)
        try:
            signup = OutreachMentorSignup.objects.for_organization(
                shift.organization
            ).get(adult=request.user.adult_profile, shift=shift)
            log_deletion(
                resource=signup,
                request=request,
                before={
                    "adult": str(signup.adult),
                    "shift": f"{shift.event.name} ({shift.date})",
                },
                notes=f"Mentor support signup cancelled for shift on {shift.date}.",
            )
            signup.delete()
            messages.success(request, "Support signup cancelled.")
        except OutreachMentorSignup.DoesNotExist:
            messages.error(request, "You are not signed up to support this shift.")
        except AttributeError:
            messages.error(request, "Only mentors can cancel support signups.")

        return redirect("outreach:event_list", program_id=self.program.id)


class OutreachShiftManageSignupsView(
    LoginRequiredMixin, OutreachProgramMixin, DynamicWritePermissionMixin, View
):
    section = "outreach"

    def dispatch(self, request, *args, **kwargs):
        # A shift that has ended becomes view-only for everyone except
        # mentors/lead mentors (so rosters and attendance can still be
        # corrected after the fact). Resolve the program/shift directly here
        # because the parent mixin hasn't populated ``self.program`` yet.
        org = getattr(request, "organization", None)
        self.program = get_object_or_404(
            Program.objects.for_organization(org), pk=kwargs.get("program_id")
        )
        shift = get_object_or_404(self.get_shift_queryset(), pk=kwargs.get("shift_pk"))
        if shift.is_past and not user_is_mentor_or_lead(
            request.user, org=request.organization
        ):
            messages.error(
                request, "This shift has ended and can no longer be changed."
            )
            return redirect("outreach:event_list", program_id=self.program.id)
        return super().dispatch(request, *args, **kwargs)

    def get_object(self):
        return get_object_or_404(
            self.get_shift_queryset(), pk=self.kwargs.get("shift_pk")
        )

    def get(self, request, program_id, shift_pk):
        shift = self.get_object()
        form = OutreachManageSignupsForm(shift=shift)
        return render(
            request,
            "outreach/_manage_signups_modal_content.html",
            {
                "shift": shift,
                "form": form,
                "program": self.program,
            },
        )

    def post(self, request, program_id, shift_pk):
        shift = self.get_object()
        form = OutreachManageSignupsForm(request.POST, shift=shift)
        if form.is_valid():
            form.save()
            messages.success(
                request,
                f"Signups for {shift.event.name} on {localize(shift.date)} updated successfully.",
            )
        else:
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(
                        request,
                        (
                            f"{field.capitalize()}: {error}"
                            if field != "__all__"
                            else error
                        ),
                    )

        return redirect("outreach:event_list", program_id=self.program.id)


class OutreachShiftManageMentorSignupsView(
    LoginRequiredMixin, OutreachProgramMixin, LeadMentorRequiredMixin, View
):
    """Lead Mentor-only management of which mentors support a shift.

    Mentors can manage student signups themselves, but adjusting the mentor
    support roster is reserved for Lead Mentors. There is no capacity limit
    on mentor signups, so editing is a simple add/remove picker.
    """

    def get_object(self):
        return get_object_or_404(
            self.get_shift_queryset(), pk=self.kwargs.get("shift_pk")
        )

    def get(self, request, program_id, shift_pk):
        shift = self.get_object()
        form = OutreachManageMentorSignupsForm(shift=shift)
        return render(
            request,
            "outreach/_manage_mentor_signups_modal_content.html",
            {
                "shift": shift,
                "form": form,
                "program": self.program,
            },
        )

    def post(self, request, program_id, shift_pk):
        shift = self.get_object()
        form = OutreachManageMentorSignupsForm(request.POST, shift=shift)
        if form.is_valid():
            form.save()
            messages.success(
                request,
                f"Mentor signups for {shift.event.name} on {localize(shift.date)} "
                "updated successfully.",
            )
        else:
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(
                        request,
                        (
                            f"{field.capitalize()}: {error}"
                            if field != "__all__"
                            else error
                        ),
                    )

        return redirect("outreach:event_list", program_id=self.program.id)


class OutreachStudentStatsView(
    LoginRequiredMixin, OutreachProgramMixin, DynamicReadPermissionMixin, View
):
    section = "outreach"

    def get(self, request, program_id):
        from programs.utils import active_students_in_program

        organization = request.organization or self.program.organization
        students = (
            active_students_in_program(self.program, organization=organization)
            .annotate(
                display_first_name=Coalesce("preferred_first_name", "legal_first_name")
            )
            .order_by("display_first_name", "last_name")
        )

        # Prefetch signups and shifts to avoid N+1
        students = students.prefetch_related(
            Prefetch(
                "outreach_signups",
                queryset=OutreachSignup.objects.for_organization(organization)
                .filter(
                    shift__event__program=self.program,
                    student__organization=organization,
                )
                .select_related("shift", "shift__event"),
                to_attr="program_signups",
            )
        )

        students = list(students)
        student_ids = [student.pk for student in students]
        signups_by_student = {
            student.pk: student.program_signups for student in students
        }
        overlap_hours_by_student = get_attendance_overlap_hours_by_student(
            student_ids,
            self.program,
            organization,
            signups_by_student=signups_by_student,
        )
        student_stats = []
        for student in students:
            signups = student.program_signups
            stats = compute_outreach_stats(signups)
            student_stats.append(
                {
                    "student_id": student.pk,
                    "name": student.full_name,
                    "championed": stats["championed_count"],
                    "hours": stats["total_outreach_hours"],
                    "pending_hours": stats["pending_outreach_hours"],
                    "unconfirmed_count": stats["unconfirmed_count"],
                    "overlap_hours": overlap_hours_by_student.get(student.pk, 0.0),
                }
            )

        return render(
            request,
            "outreach/_student_stats_modal_content.html",
            {
                "student_stats": student_stats,
                "program": self.program,
            },
        )


def _render_outreach_student_stats_detail(
    request, program, student, organization, *, is_self_view=False
):
    event_name = request.GET.get("event_name", "").strip()
    signups = (
        OutreachSignup.objects.for_organization(organization)
        .filter(
            organization=organization,
            student=student,
            student__organization=organization,
            shift__organization=organization,
            shift__event__organization=organization,
            shift__event__program=program,
        )
        .select_related("shift", "shift__event")
    )
    if event_name:
        signups = signups.filter(shift__event__name__icontains=event_name)

    signups = list(
        signups.order_by("-shift__date", "-shift__start_time", "shift__event__name")
    )
    stats = compute_outreach_stats(signups)
    entries = []
    for signup in signups:
        is_completed = signup.is_finalized
        entries.append(
            {
                "signup": signup,
                "is_completed": is_completed,
                "is_past": signup.shift.is_past,
                "hours": (
                    signup.attended_hours
                    if is_completed and signup.attended_hours
                    else signup.shift.duration_hours
                ),
            }
        )

    return render(
        request,
        "outreach/student_stats_detail.html",
        {
            "program": program,
            "student": student,
            "entries": entries,
            "event_name": event_name,
            "completed_hours": stats["total_outreach_hours"],
            "pending_hours": stats["pending_outreach_hours"],
            "total_hours": (
                stats["total_outreach_hours"] + stats["pending_outreach_hours"]
            ),
            "unconfirmed_count": stats["unconfirmed_count"],
            "is_self_view": is_self_view,
        },
    )


class OutreachStudentDetailStatsView(LoginRequiredMixin, OutreachProgramMixin, View):
    def get(self, request, program_id, student_id):
        from programs.utils import active_students_in_program

        organization = request.organization or self.program.organization
        if not user_is_mentor_or_lead(
            request.user, org=organization
        ) or not can_user_read(
            request.user, "outreach", obj=self.program, org=organization
        ):
            messages.error(request, "You do not have permission to view student hours.")
            return redirect("home")

        student = get_object_or_404(
            active_students_in_program(self.program, organization=organization)
            .filter(organization=organization)
            .distinct(),
            pk=student_id,
        )
        if not can_user_read(request.user, "outreach", obj=student, org=organization):
            messages.error(request, "You do not have permission to view student hours.")
            return redirect("home")

        return _render_outreach_student_stats_detail(
            request, self.program, student, organization
        )


class OutreachMyStudentStatsView(LoginRequiredMixin, OutreachProgramMixin, View):
    def get(self, request, program_id):
        from programs.utils import active_students_in_program

        organization = request.organization or self.program.organization
        try:
            student = request.user.student_profile
        except (Student.DoesNotExist, AttributeError):
            raise Http404

        if student.organization_id != organization.pk:
            raise Http404
        if (
            not active_students_in_program(self.program, organization=organization)
            .filter(pk=student.pk, organization=organization)
            .exists()
        ):
            raise Http404
        if not can_user_read(
            request.user, "outreach", obj=self.program, org=organization
        ) or not can_user_read(request.user, "outreach", obj=student, org=organization):
            messages.error(request, "You do not have permission to view student hours.")
            return redirect("home")

        return _render_outreach_student_stats_detail(
            request, self.program, student, organization, is_self_view=True
        )


class OutreachShiftCheckInView(LoginRequiredMixin, OutreachProgramMixin, View):
    """Phone-first check-in/out station for a single outreach shift.

    Mentors/lead mentors always have access; a shift's champion may operate
    it until every signup has been stamped in and out, or the grace window
    after the shift ends (see ``can_operate_checkin``). Walk-up students are
    added as helpers and bypass the helper capacity limit.
    """

    template_name = "outreach/_checkin.html"

    def _get_shift(self):
        return get_object_or_404(
            self.get_shift_queryset(), pk=self.kwargs.get("shift_pk")
        )

    def get(self, request, program_id, shift_pk):
        shift = self._get_shift()
        organization = request.organization or self.program.organization
        if not can_view_checkin(request.user, shift, organization=organization):
            messages.error(request, "You can't view this shift's check-in page.")
            return redirect("outreach:event_list", program_id=self.program.id)

        from programs.utils import active_students_in_program

        signups = (
            OutreachSignup.objects.for_organization(organization)
            .filter(shift=shift, student__organization=organization)
            .select_related("student")
            .order_by("student__legal_first_name", "student__last_name")
        )
        active_students = (
            active_students_in_program(self.program, organization=organization)
            .annotate(
                display_first_name=Coalesce("preferred_first_name", "legal_first_name")
            )
            .order_by("display_first_name", "last_name")
        )

        return render(
            request,
            self.template_name,
            {
                "shift": shift,
                "program": self.program,
                "signups": signups,
                "signed_up_student_ids": set(
                    signups.values_list("student_id", flat=True)
                ),
                "active_students": active_students,
                "can_operate": can_operate_checkin(
                    request.user, shift, organization=organization
                ),
            },
        )

    def post(self, request, program_id, shift_pk):
        from programs.utils import active_students_in_program

        shift = self._get_shift()
        organization = request.organization or self.program.organization
        if not can_operate_checkin(request.user, shift, organization=organization):
            messages.error(
                request, "This shift's check-in is locked. Ask a mentor for help."
            )
            return redirect(
                "outreach:shift_check_in",
                program_id=program_id,
                shift_pk=shift_pk,
            )

        action = request.POST.get("action")
        student_id = request.POST.get("student_id")
        now = timezone.now()

        # Guard against an empty/malformed student_id: Django's ORM raises a
        # ValueError when filtering an integer PK with '' (503 in prod).
        if action in ("check_in", "check_out", "walk_up", "set_times") and (
            not student_id or not str(student_id).isdigit()
        ):
            messages.error(request, "Please select a student first.")
            return redirect(
                "outreach:shift_check_in",
                program_id=program_id,
                shift_pk=shift_pk,
            )

        if action in ("check_in", "check_out"):
            signup = (
                OutreachSignup.objects.for_organization(organization)
                .filter(
                    shift=shift,
                    student_id=student_id,
                    student__organization=organization,
                )
                .select_related("student")
                .first()
            )
            if signup is None:
                messages.error(request, "That student isn't signed up for this shift.")
            elif action == "check_in":
                signup.checked_in_at = now
                signup.save(update_fields=["checked_in_at"])
            else:
                signup.checked_out_at = now
                signup.save(update_fields=["checked_out_at"])
        elif action == "check_in_all":
            updated = (
                OutreachSignup.objects.for_organization(organization)
                .filter(
                    shift=shift,
                    student__organization=organization,
                    checked_in_at__isnull=True,
                )
                .update(checked_in_at=now)
            )
            if updated:
                messages.success(request, f"Checked in all {updated} student(s).")
        elif action == "check_out_all":
            updated = (
                OutreachSignup.objects.for_organization(organization)
                .filter(
                    shift=shift,
                    student__organization=organization,
                    checked_out_at__isnull=True,
                )
                .update(checked_out_at=now)
            )
            if updated:
                messages.success(request, f"Checked out all {updated} student(s).")
        elif action == "walk_up":
            student = (
                active_students_in_program(self.program, organization=organization)
                .filter(pk=student_id)
                .first()
            )
            if student is None:
                messages.error(request, "That's not a valid student for this program.")
            else:
                signup, created = OutreachSignup.objects.get_or_create(
                    organization=organization,
                    shift=shift,
                    student=student,
                    defaults={
                        "role": OutreachSignup.HELPER,
                        "checked_in_at": now,
                    },
                )
                if not created and signup.checked_in_at is None:
                    signup.checked_in_at = now
                    signup.save(update_fields=["checked_in_at"])
                if created:
                    messages.success(request, f"{student.display_name} checked in.")
        elif action == "set_times":
            signup = (
                OutreachSignup.objects.for_organization(organization)
                .filter(
                    shift=shift,
                    student_id=student_id,
                    student__organization=organization,
                )
                .select_related("student")
                .first()
            )
            if signup is None:
                messages.error(request, "That student isn't signed up for this shift.")
            else:
                form = OutreachSetTimesForm(request.POST)
                if form.is_valid():
                    cleaned = form.cleaned_data
                    signup.checked_in_at = cleaned["checked_in_at"]
                    signup.checked_out_at = cleaned["checked_out_at"]
                    signup.save(update_fields=["checked_in_at", "checked_out_at"])
                    messages.success(
                        request, f"Updated times for {signup.student.display_name}."
                    )
                else:
                    for errors in form.errors.values():
                        for error in errors:
                            messages.error(
                                request, f"{signup.student.display_name}: {error}"
                            )
        else:
            messages.error(request, "Unknown action.")

        return redirect(
            "outreach:shift_check_in",
            program_id=program_id,
            shift_pk=shift_pk,
        )
