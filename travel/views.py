import logging
from datetime import date
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Case, F, IntegerField, Max, Prefetch, Q, Value, When
from django.db.models.functions import Coalesce, Lower, NullIf
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.generic import CreateView, DeleteView, ListView, UpdateView, View

from audit.events import AuditEvent
from audit.mixins import AuditedDeleteMixin
from audit.service import log_deletion, log_event
from organizations.models import UserOrganizationMembership
from programs.models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Program,
    Student,
)
from programs.permission_views import (
    LeadMentorRequiredMixin,
    can_user_delete,
    can_user_read,
    can_user_write,
    get_user_role,
    user_is_lead_mentor,
    user_is_mentor_or_lead,
    user_is_parent,
)
from programs.utils import active_students_in_program
from programs.utils.balances import (
    InconsistentBalanceStatementError,
    TenantBalanceStatementCalculator,
)
from programs.views.mixins import DynamicReadPermissionMixin
from travel.forms import (
    TravelApprovalForm,
    TravelCompetitionRSVPForm,
    TravelCostOptionFormSet,
    TravelDepartureFormSet,
    TravelEventForm,
    TravelMentorDepartureForm,
    TravelMentorStaffSignupForm,
    TravelParentChaperoneStaffForm,
    TravelRoomAssignmentsForm,
    TravelSignedPermissionFormUpload,
    TravelSignupBulkEditForm,
    TravelSignupCostForm,
    TravelSignupDepartureForm,
    TravelSignupForm,
    TravelStaffDecisionForm,
    TravelStaffSignupForm,
)
from travel.models import (
    TravelCompetitionRSVP,
    TravelCostOption,
    TravelDeparture,
    TravelEvent,
    TravelMentorSignup,
    TravelParentChaperoneSignup,
    TravelReapprovalSnapshot,
    TravelReminderDelivery,
    TravelSignedPermissionForm,
    TravelSignup,
)
from travel.reminders import run_manual_travel_reminders
from travel.services import (
    build_trip_cancellation_notice,
    notify_approved_trip_changes,
    notify_competition_rsvp,
    notify_mentor_signup_cancelled,
    notify_mentor_signup_created,
    notify_parent_chaperone_signup_cancelled,
    notify_parent_chaperone_signup_created,
    notify_signed_permission_uploaded,
    notify_signup_approved,
    notify_signup_choices_updated,
    notify_signup_created,
    notify_signup_decision_undone,
    notify_signup_declined,
    notify_signup_departure_changed,
    notify_signup_withdrawn,
    notify_trip_cancelled,
    trip_change_summary,
    trip_notification_changes,
)
from travel.utils import signed_permission_form_prefetches

logger = logging.getLogger(__name__)
_UNSET_DEPARTURE = object()


def _notify_signup_created_after_commit(request, signup):
    try:
        sent = notify_signup_created(signup)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "Travel signup notification delivery failed "
            "(signup_id=%s, event_id=%s, error_type=%s).",
            signup.pk,
            signup.event_id,
            type(exc).__name__,
        )
        sent = False
    if sent is not True:
        messages.warning(
            request,
            "The signup was saved, but its email notice could not be confirmed "
            "for every recipient. Review family contact details and follow up directly.",
        )


def _notify_with_warning(request, notifier, *args, **kwargs):
    try:
        sent = notifier(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "Travel notification delivery failed (action=%s, error_type=%s).",
            notifier.__name__,
            type(exc).__name__,
        )
        sent = False
    if sent is not True:
        messages.warning(
            request,
            "The change was saved, but one or more email notices could not be "
            "confirmed. Review contact details and email history, then follow up directly.",
        )
    return sent


def _lead_mentor_user_ids(users, organization):
    users_by_id = {user.pk: user for user in users if user is not None}
    lead_mentor_ids = {
        user_id for user_id, user in users_by_id.items() if user.is_superuser
    }
    remaining_user_ids = set(users_by_id) - lead_mentor_ids
    organization_id = getattr(organization, "pk", organization)
    if not remaining_user_ids or organization_id is None:
        return lead_mentor_ids

    membership_rows = UserOrganizationMembership.objects.filter(
        user_id__in=remaining_user_ids
    ).values_list("user_id", "organization_id", "role", "is_active")
    users_with_memberships = set()
    for user_id, row_organization_id, role, is_active in membership_rows:
        users_with_memberships.add(user_id)
        if (
            row_organization_id == organization_id
            and role == "LeadMentor"
            and is_active
        ):
            lead_mentor_ids.add(user_id)

    legacy_user_ids = remaining_user_ids - users_with_memberships
    if legacy_user_ids:
        lead_mentor_ids.update(
            get_user_model()
            .objects.filter(pk__in=legacy_user_ids, groups__name="LeadMentor")
            .values_list("pk", flat=True)
        )
    return lead_mentor_ids


def _event_travelers(event, organization, *, for_update=False, include_students=True):
    active_statuses = (TravelSignup.INTERESTED, TravelSignup.APPROVED)
    if include_students:
        student_signups = (
            TravelSignup.objects.for_organization(organization)
            .filter(
                organization=organization,
                event=event,
                event__organization=organization,
                event__program__organization=organization,
                student__organization=organization,
                status__in=active_statuses,
            )
            .select_related("student")
            .order_by("student_id", "pk")
        )
        if for_update:
            student_signups = student_signups.select_for_update()
        student_signups = sorted(
            student_signups,
            key=lambda signup: (
                signup.student.display_name.casefold(),
                signup.student_id,
            ),
        )
        students = [
            {
                "person": signup.student,
                "name": signup.student.display_name,
                "role_label": "Student",
                "room_number": signup.room_number,
                "room_field": f"room_student_{signup.pk}",
                "assignments": [signup],
                "phone_number": signup.student.phone_number,
                "guardians": [],
            }
            for signup in student_signups
        ]
    else:
        students = []

    adults_by_id = {}
    mentor_signups = (
        TravelMentorSignup.objects.for_organization(organization)
        .filter(
            organization=organization,
            event=event,
            event__organization=organization,
            event__program__organization=organization,
            adult__organization=organization,
        )
        .select_related("adult", "adult__user")
    )
    if for_update:
        mentor_signups = mentor_signups.select_for_update(of=("self",))
    mentor_signups = list(mentor_signups)
    lead_mentor_user_ids = _lead_mentor_user_ids(
        (signup.adult.user for signup in mentor_signups), organization
    )
    for signup in mentor_signups:
        traveler = adults_by_id.setdefault(
            signup.adult_id,
            {
                "person": signup.adult,
                "name": signup.adult.display_name,
                "room_number": signup.room_number,
                "room_field": f"room_adult_{signup.adult_id}",
                "assignments": [],
                "roles": [],
                "phone_number": signup.adult.phone_number,
                "room_numbers": [],
            },
        )
        mentor_role = (
            "Lead Mentor" if signup.adult.user_id in lead_mentor_user_ids else "Mentor"
        )
        traveler["roles"].append(mentor_role)
        traveler["room_numbers"].append(signup.room_number)
        traveler["assignments"].append(signup)

    chaperone_signups = (
        TravelParentChaperoneSignup.objects.for_organization(organization)
        .filter(
            organization=organization,
            event=event,
            event__organization=organization,
            event__program__organization=organization,
            adult__organization=organization,
        )
        .select_related("adult")
    )
    if for_update:
        chaperone_signups = chaperone_signups.select_for_update()
    for signup in chaperone_signups:
        traveler = adults_by_id.setdefault(
            signup.adult_id,
            {
                "person": signup.adult,
                "name": signup.adult.display_name,
                "room_number": signup.room_number,
                "room_field": f"room_adult_{signup.adult_id}",
                "assignments": [],
                "roles": [],
                "phone_number": signup.adult.phone_number,
                "room_numbers": [],
            },
        )
        traveler["roles"].append("Parent chaperone")
        traveler["room_numbers"].append(signup.room_number)
        traveler["assignments"].append(signup)

    adults = sorted(adults_by_id.values(), key=lambda row: row["name"].casefold())
    for adult in adults:
        adult["role_label"] = " and ".join(adult["roles"])
        room_numbers = {number for number in adult.pop("room_numbers") if number}
        adult["room_number"] = room_numbers.pop() if len(room_numbers) == 1 else None
    return students, adults


def _attach_program_payment_status(signups, program, organization):
    active_signups = [
        signup
        for signup in signups
        if signup.status in (TravelSignup.INTERESTED, TravelSignup.APPROVED)
    ]
    for signup in active_signups:
        signup.payment_status_available = False
        signup.trip_charge_posted = signup.balance_amount is not None
    if not active_signups:
        return

    students = {signup.student_id: signup.student for signup in active_signups}
    calculator = TenantBalanceStatementCalculator(
        organization, students.values(), [program]
    )
    for signup in active_signups:
        try:
            balance_data = calculator.get_balance_data(signup.student, program)
        except InconsistentBalanceStatementError:
            continue
        signup.program_balance = balance_data["balance"]
        signup.payment_status_available = True


def _attach_event_guardians(students, organization):
    if not students:
        return

    student_rows = {row["person"].pk: row for row in students}
    relationships = (
        AdultStudentRelationship.objects.for_organization(organization)
        .filter(
            organization=organization,
            student_id__in=student_rows,
            student__organization=organization,
            adult__organization=organization,
        )
        .select_related("adult", "student")
        .order_by("student_id", "adult__legal_first_name", "adult__last_name")
    )
    for relationship in relationships:
        student_rows[relationship.student_id]["guardians"].append(
            {
                "name": relationship.adult.display_name,
                "phone_number": relationship.adult.phone_number,
            }
        )


def _user_can_view_travel_event(request, event):
    organization = getattr(request, "organization", None)
    if user_is_lead_mentor(request.user, org=organization):
        return True

    active_signups = TravelSignup.objects.for_organization(organization).filter(
        organization=organization,
        event=event,
        event__organization=organization,
        event__program__organization=organization,
        student__organization=organization,
        status__in=(TravelSignup.INTERESTED, TravelSignup.APPROVED),
    )
    try:
        student = request.user.student_profile
    except (Student.DoesNotExist, AttributeError):
        student = None
    if (
        student is not None
        and student.organization_id == getattr(organization, "pk", None)
        and active_signups.filter(student=student).exists()
    ):
        return True

    try:
        adult = request.user.adult_profile
    except (Adult.DoesNotExist, AttributeError):
        adult = None
    if adult is None or adult.organization_id != getattr(organization, "pk", None):
        return False

    if user_is_mentor_or_lead(request.user, org=organization) and (
        TravelMentorSignup.objects.for_organization(organization)
        .filter(
            organization=organization,
            event=event,
            event__organization=organization,
            adult=adult,
            adult__organization=organization,
        )
        .exists()
    ):
        return True

    if user_is_parent(request.user, org=organization):
        if (
            TravelParentChaperoneSignup.objects.for_organization(organization)
            .filter(
                organization=organization,
                event=event,
                event__organization=organization,
                adult=adult,
                adult__organization=organization,
            )
            .exists()
        ):
            return True
        return (
            AdultStudentRelationship.objects.for_organization(organization)
            .filter(
                organization=organization,
                adult=adult,
                adult__organization=organization,
                student__organization=organization,
                student_id__in=active_signups.values("student_id"),
            )
            .exists()
        )
    return False


class TravelProgramMixin:
    """404 unless the program has the ``travel`` feature enabled, and inject
    the program into context/success URLs.

    Students/Parents only reach the travel pages when the program has the
    ``travel`` feature enabled; mentors and Lead Mentors may always access
    them (follows the ``orders`` pattern).
    """

    def dispatch(self, request, *args, **kwargs):
        org = getattr(request, "organization", None)
        time_zone = (
            org.get_setting("time_zone") or settings.TIME_ZONE
            if org is not None
            else settings.TIME_ZONE
        )
        with timezone.override(time_zone):
            self.program = get_object_or_404(
                Program.objects.for_organization(org), pk=kwargs.get("program_id")
            )
            is_mentor = user_is_mentor_or_lead(request.user, org=org)
            if (
                not self.program.features.filter(key="travel").exists()
                and not is_mentor
            ):
                raise Http404("Travel is not enabled for this program.")
            return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["program"] = self.program
        return context

    def get_success_url(self):
        return reverse("travel:event_list", kwargs={"program_id": self.program.id})


def _local_travel_signups(organization, program):
    return (
        TravelSignup.objects.for_organization(organization)
        .filter(
            organization=organization,
            event__organization=organization,
            event__program=program,
            event__program__organization=organization,
            student__organization=organization,
        )
        .filter(
            Q(departure__isnull=True)
            | Q(
                departure__organization=organization,
                departure__event_id=F("event_id"),
            )
        )
    )


def _locked_local_travel_signup(organization, program, pk):
    signup = get_object_or_404(_local_travel_signups(organization, program), pk=pk)
    event = get_object_or_404(
        TravelEvent.objects.for_organization(organization).select_for_update(),
        pk=signup.event_id,
        program=program,
        organization=organization,
    )
    return get_object_or_404(
        _local_travel_signups(organization, program)
        .select_for_update(of=("self",))
        .select_related("student", "event", "departure"),
        pk=pk,
        event=event,
    )


def _parent_signup_students(user, organization, program):
    students = active_students_in_program(program, organization=organization).filter(
        is_incomplete_application_profile=False
    )
    if not user_is_parent(user, org=organization):
        return students.none()
    parent = getattr(user, "adult_profile", None)
    if (
        not parent
        or not parent.is_parent
        or parent.organization_id != organization.pk
        or parent.is_incomplete_application_profile
    ):
        return students.none()
    child_ids = (
        AdultStudentRelationship.objects.for_organization(organization)
        .filter(
            organization=organization,
            adult=parent,
            student__organization=organization,
        )
        .values("student_id")
    )
    enrollment_ids = (
        Enrollment.objects.for_organization(organization)
        .filter(
            organization=organization,
            program=program,
            active=True,
            student__organization=organization,
        )
        .values("student_id")
    )
    return students.filter(pk__in=child_ids).filter(pk__in=enrollment_ids)


def _local_linked_parents(organization, student):
    parent_ids = (
        AdultStudentRelationship.objects.for_organization(organization)
        .filter(
            organization=organization,
            adult__organization=organization,
            adult__is_parent=True,
            adult__is_incomplete_application_profile=False,
            student=student,
            student__organization=organization,
            student__is_incomplete_application_profile=False,
        )
        .values_list("adult_id", flat=True)
    )
    return list(
        Adult.objects.for_organization(organization)
        .filter(
            pk__in=parent_ids,
            organization=organization,
            is_parent=True,
        )
        .order_by("legal_first_name", "last_name", "pk")
    )


def _local_linked_parents_by_student(organization, student_ids):
    relationships = (
        AdultStudentRelationship.objects.for_organization(organization)
        .filter(
            organization=organization,
            adult__organization=organization,
            adult__is_parent=True,
            adult__is_incomplete_application_profile=False,
            student_id__in=student_ids,
            student__organization=organization,
            student__is_incomplete_application_profile=False,
        )
        .select_related("adult")
        .order_by(
            "student_id",
            "adult__legal_first_name",
            "adult__last_name",
            "adult_id",
        )
    )
    parents_by_student = {}
    for relationship in relationships:
        parents_by_student.setdefault(relationship.student_id, []).append(
            relationship.adult
        )
    return parents_by_student


def _staff_decision_choices(signup):
    if signup.status == TravelSignup.INTERESTED:
        return [
            ("approve", "Approve parent decision"),
            ("decline", "Decline parent decision"),
        ]
    if signup.status == TravelSignup.APPROVED:
        return [
            ("decline", "Change decision to declined"),
            ("reopen", "Reopen for parent decision"),
        ]
    if signup.status == TravelSignup.DECLINED:
        return [
            ("approve", "Change decision to approved"),
            ("reopen", "Reopen for parent decision"),
        ]
    return []


def _staff_decision_requires_permission_acknowledgment(signup, decisions):
    return (
        "approve" in {value for value, _label in decisions}
        and signup.event.requires_permission_form
        and (
            signup.status != TravelSignup.INTERESTED
            or signup.needs_permission_acknowledgment
        )
    )


def _record_staff_parent_decision(
    signup, decision, parent, recorded_by, permission_acknowledged=False
):
    if decision == "approve":
        if signup.status == TravelSignup.DECLINED:
            signup.undo_decision()
        signup.approve(
            parent,
            permission_acknowledged=permission_acknowledged,
            acknowledged_by=parent.display_name,
            recorded_by=recorded_by,
        )
        notification = notify_signup_approved
        decision_message = (
            f"Recorded {parent}'s in-person approval for {signup.student} "
            f"for {signup.event.name} at ${signup.approved_total}."
        )
    elif decision == "decline":
        if signup.status == TravelSignup.APPROVED:
            signup.undo_decision()
        signup.decline()
        notification = notify_signup_declined
        decision_message = (
            f"Recorded {parent}'s in-person decision to decline "
            f"{signup.student} for {signup.event.name}."
        )
    else:
        signup.undo_decision()
        notification = notify_signup_decision_undone
        decision_message = (
            f"Recorded {parent}'s request to reopen the decision for "
            f"{signup.student} / {signup.event.name}; it is awaiting "
            "approval again."
        )
    signup.save()
    return notification, decision_message


def _current_signed_forms(organization):
    return signed_permission_form_prefetches(organization)[0]


def _outdated_signed_forms(organization):
    return signed_permission_form_prefetches(organization)[1]


class MentorTripDetailsReadPermissionMixin:
    def dispatch(self, request, *args, **kwargs):
        org = getattr(request, "organization", None)
        if get_user_role(request.user, org=org) == "Mentor" and not can_user_read(
            request.user, "travel_details", self.program, org=org
        ):
            messages.error(
                request, "You do not have permission to access that section."
            )
            return redirect("home")
        return super().dispatch(request, *args, **kwargs)


class TravelSendRemindersView(
    LoginRequiredMixin, TravelProgramMixin, LeadMentorRequiredMixin, View
):
    def get_event(self, request, pk):
        org = getattr(request, "organization", None)
        if org is None or not org.is_active:
            raise Http404
        return get_object_or_404(
            TravelEvent.objects.for_organization(org),
            pk=pk,
            organization=org,
            program=self.program,
            program__organization=org,
        )

    def get(self, request, program_id, pk):
        return render(
            request,
            "travel/send_reminders.html",
            {"event": self.get_event(request, pk), "program": self.program},
        )

    def post(self, request, program_id, pk):
        event = self.get_event(request, pk)
        summary = run_manual_travel_reminders(request.organization, event)
        message = (
            f"Travel reminders: sent={summary['sent']}, failed={summary['failed']}, "
            f"unknown={summary['unknown']}, no recipients={summary['no_recipients']}, "
            f"skipped={summary['skipped']}."
        )
        if summary["failed"] or summary["unknown"] or summary["no_recipients"]:
            messages.warning(
                request,
                message
                + " Review the trip roster and email history before following up.",
            )
        else:
            messages.success(request, message)
        return redirect("travel:event_list", program_id=self.program.pk)


class TravelEventListView(
    LoginRequiredMixin,
    TravelProgramMixin,
    MentorTripDetailsReadPermissionMixin,
    DynamicReadPermissionMixin,
    ListView,
):
    model = TravelEvent
    template_name = "travel/event_overview.html"
    context_object_name = "events"
    section = "travel"

    def get_queryset(self):
        org = getattr(self.request, "organization", None)
        return (
            TravelEvent.objects.for_organization(org)
            .filter(program=self.program, organization=org)
            .order_by("start_date", "name")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        org = getattr(self.request, "organization", None)
        role = get_user_role(user, org=org)
        events = list(context["events"])
        context["events"] = events
        context["user_role"] = role
        context["is_lead"] = user_is_lead_mentor(user, org=org)
        context["can_edit"] = context["is_lead"] or (
            role == "Mentor"
            and can_user_write(user, "travel_details", self.program, org=org)
        )
        context["can_manage"] = context["is_lead"]
        context["can_add"] = context["can_edit"]
        context["parent_has_pending"] = False

        if role == "Student":
            try:
                student = user.student_profile
            except Student.DoesNotExist:
                student = None
            signup_filter = {"student": student} if student else {"pk__in": []}
        elif user_is_parent(user, org=org):
            try:
                adult = user.adult_profile
            except Exception:
                adult = None
            child_ids = (
                AdultStudentRelationship.objects.for_organization(org)
                .filter(adult=adult, student__organization=org)
                .values_list("student_id", flat=True)
                if org is not None
                and adult is not None
                and adult.organization_id == org.pk
                else []
            )
            signup_filter = {"student_id__in": child_ids}
        elif context["is_lead"]:
            signup_filter = {}
        else:
            signup_filter = {"pk__in": []}

        active_signups = list(
            TravelSignup.objects.for_organization(org)
            .filter(
                event__in=events,
                event__program=self.program,
                event__organization=org,
                student__organization=org,
                status__in=(TravelSignup.INTERESTED, TravelSignup.APPROVED),
                **signup_filter,
            )
            .select_related("event", "student", "departure")
            .prefetch_related(_current_signed_forms(org), _outdated_signed_forms(org))
        )
        signups_by_event = {}
        for signup in active_signups:
            signups_by_event.setdefault(signup.event_id, []).append(signup)

        for event in events:
            signups = signups_by_event.get(event.pk, [])
            outstanding_signups = [
                signup for signup in signups if signup.outstanding_readiness_labels
            ]
            event.travel_active_signup_count = len(signups)
            event.travel_ready_signup_count = len(signups) - len(outstanding_signups)
            event.viewer_needs_action = bool(outstanding_signups) and not event.is_past
            event.viewer_past_trip_needs_attention = bool(
                outstanding_signups and event.is_past
            )
            if context["is_lead"]:
                event.travel_outstanding_signups = outstanding_signups
            if user_is_parent(user, org=org):
                context["parent_has_pending"] = context["parent_has_pending"] or any(
                    signup.status == TravelSignup.INTERESTED for signup in signups
                )

        upcoming_events = [event for event in events if not event.is_past]
        past_events = [event for event in events if event.is_past]
        past_events.sort(key=lambda event: (event.start_date, event.name), reverse=True)
        context["upcoming_events"] = upcoming_events
        context["past_events"] = past_events
        context["past_trip_attention_count"] = sum(
            event.viewer_past_trip_needs_attention for event in past_events
        )
        return context


class TravelEventDetailView(
    LoginRequiredMixin,
    TravelProgramMixin,
    MentorTripDetailsReadPermissionMixin,
    DynamicReadPermissionMixin,
    ListView,
):
    model = TravelEvent
    template_name = "travel/event_detail.html"
    context_object_name = "events"
    section = "travel"

    def get_queryset(self):
        org = getattr(self.request, "organization", None)
        signups_qs = (
            TravelSignup.objects.for_organization(org)
            .filter(
                event__program=self.program,
                event__organization=org,
                student__organization=org,
            )
            .filter(
                Q(departure__isnull=True)
                | Q(departure__organization=org, departure__event_id=F("event_id"))
            )
            .select_related(
                "student",
                "departure",
                "approved_by",
                "approved_by__user",
                "approval_recorded_by",
                "event",
            )
            .prefetch_related(
                "cost_items",
                _current_signed_forms(org),
                _outdated_signed_forms(org),
                Prefetch(
                    "student__adultstudentrelationship_set",
                    queryset=AdultStudentRelationship.objects.for_organization(org)
                    .filter(
                        organization=org,
                        adult__organization=org,
                        student__organization=org,
                        adult__is_incomplete_application_profile=False,
                        student__is_incomplete_application_profile=False,
                    )
                    .select_related("adult", "student"),
                    to_attr="tenant_contact_relationships",
                ),
                Prefetch(
                    "reminder_deliveries",
                    queryset=TravelReminderDelivery.objects.for_organization(org)
                    .filter(
                        organization=org,
                        status__in=(
                            TravelReminderDelivery.Status.PENDING,
                            TravelReminderDelivery.Status.FAILED,
                            TravelReminderDelivery.Status.UNKNOWN,
                            TravelReminderDelivery.Status.NO_RECIPIENTS,
                        ),
                    )
                    .order_by("-created_at"),
                    to_attr="travel_reminder_delivery_problems",
                ),
            )
            .order_by(
                Case(
                    When(status=TravelSignup.APPROVED, then=Value(0)),
                    When(status=TravelSignup.INTERESTED, then=Value(1)),
                    When(status=TravelSignup.DECLINED, then=Value(2)),
                    When(status=TravelSignup.WITHDRAWN, then=Value(3)),
                    default=Value(4),
                    output_field=IntegerField(),
                ),
                Lower(
                    Coalesce(
                        NullIf("student__preferred_first_name", Value("")),
                        "student__legal_first_name",
                    )
                ),
                Lower("student__last_name"),
                "student__pk",
            )
        )
        departures_qs = TravelDeparture.objects.for_organization(org).filter(
            event__organization=org
        )
        cost_options_qs = TravelCostOption.objects.for_organization(org).filter(
            event__organization=org
        )
        mentors_qs = (
            TravelMentorSignup.objects.for_organization(org)
            .filter(
                event__program=self.program,
                event__organization=org,
                adult__organization=org,
            )
            .select_related("adult", "departure", "event")
            .order_by(
                Lower(
                    Coalesce(
                        NullIf("adult__preferred_first_name", Value("")),
                        "adult__legal_first_name",
                    )
                ),
                Lower("adult__last_name"),
            )
        )
        chaperones_qs = (
            TravelParentChaperoneSignup.objects.for_organization(org)
            .filter(
                event__program=self.program,
                event__organization=org,
                adult__organization=org,
            )
            .select_related("adult", "departure", "event")
            .order_by(
                Lower(
                    Coalesce(
                        NullIf("adult__preferred_first_name", Value("")),
                        "adult__legal_first_name",
                    )
                ),
                Lower("adult__last_name"),
            )
        )
        competition_rsvps_qs = (
            TravelCompetitionRSVP.objects.for_organization(org)
            .filter(
                organization=org,
                event__program=self.program,
                event__organization=org,
                student__organization=org,
            )
            .select_related("student", "responded_by")
            .order_by(
                Lower(
                    Coalesce(
                        NullIf("student__preferred_first_name", Value("")),
                        "student__legal_first_name",
                    )
                ),
                Lower("student__last_name"),
                "student__pk",
            )
        )
        queryset = (
            TravelEvent.objects.for_organization(
                getattr(self.request, "organization", None)
            )
            .filter(
                program=self.program,
                organization=getattr(self.request, "organization", None),
                pk=self.kwargs["pk"],
            )
            .prefetch_related(
                Prefetch("departures", queryset=departures_qs),
                Prefetch("cost_options", queryset=cost_options_qs),
                Prefetch("signups", queryset=signups_qs),
                Prefetch("competition_rsvps", queryset=competition_rsvps_qs),
                Prefetch("mentor_signups", queryset=mentors_qs),
                Prefetch("parent_chaperones", queryset=chaperones_qs),
            )
            .order_by("start_date", "name")
        )
        return [get_object_or_404(queryset)]

    def _signup_forms(self, events):
        return {
            e.id: TravelSignupForm(
                departures=e.departures.all(),
                cost_options=e.cost_options.all(),
                requires_departure=e.departure_required_for_travel,
                departure_enabled=e.has_organized_travel,
            )
            for e in events
        }

    def _signup_edit_forms(self, signups):
        return {
            signup.pk: TravelSignupForm(
                instance=signup,
                departures=signup.event.departures.all(),
                cost_options=signup.event.cost_options.all(),
                requires_departure=signup.event.departure_required_for_travel,
                departure_enabled=signup.event.has_organized_travel,
            )
            for signup in signups
        }

    def _staff_forms(self, events):
        return {
            e.id: TravelStaffSignupForm(
                program=self.program,
                departures=e.departures.all(),
                cost_options=e.cost_options.all(),
                requires_departure=e.departure_required_for_travel,
                departure_enabled=e.has_organized_travel,
            )
            for e in events
        }

    def _chaperone_context(self, adult, is_lead, upcoming_events, event_ids):
        """Parent-chaperone bits: who can chaperone, what I've joined, and the
        Lead-Mentor add forms."""
        eligible_chaperone_ids = set(
            TravelParentChaperoneSignup.eligible_adults(self.program).values_list(
                "pk", flat=True
            )
        )
        if adult is not None:
            my_chaperones = list(
                TravelParentChaperoneSignup.objects.for_organization(
                    getattr(self.request, "organization", None)
                )
                .filter(
                    adult=adult,
                    adult__organization=getattr(self.request, "organization", None),
                    event__organization=getattr(self.request, "organization", None),
                    event__program=self.program,
                    event_id__in=event_ids,
                )
                .select_related("event", "departure")
            )
            my_chaperone_event_ids = {s.event_id for s in my_chaperones}
        else:
            my_chaperone_event_ids = set()
        context = {
            "can_chaperone": bool(
                adult is not None and adult.pk in eligible_chaperone_ids
            ),
            "my_chaperone_event_ids": my_chaperone_event_ids,
        }
        if is_lead:
            context["chaperone_staff_forms"] = {
                e.id: TravelParentChaperoneStaffForm(program=self.program)
                for e in upcoming_events
            }
        return context

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        org = getattr(self.request, "organization", None)
        role = get_user_role(user, org=org)
        context["user_role"] = role

        events = [e for e in context["events"] if e.start_date is not None]
        context["events"] = events
        context["event_detail"] = True
        context["detail_event"] = events[0]
        event_ids = [event.pk for event in events]
        is_lead = user_is_lead_mentor(user, org=org)
        last_reminders = {}
        if is_lead:
            _attach_program_payment_status(
                [signup for event in events for signup in event.signups.all()],
                self.program,
                org,
            )
            last_reminders = {
                row["signup__event_id"]: timezone.localtime(row["last_sent"])
                for row in (
                    TravelReminderDelivery.objects.for_organization(org)
                    .filter(
                        organization=org,
                        signup__organization=org,
                        signup__student__organization=org,
                        signup__event__organization=org,
                        signup__event__program=self.program,
                        signup__event__program__organization=org,
                        signup__event_id__in=[event.pk for event in events],
                        status=TravelReminderDelivery.Status.ACCEPTED,
                        completed_at__isnull=False,
                    )
                    .order_by()
                    .values("signup__event_id")
                    .annotate(last_sent=Max("completed_at"))
                )
            }
        signup_status_order = {
            TravelSignup.APPROVED: 0,
            TravelSignup.INTERESTED: 1,
            TravelSignup.DECLINED: 2,
            TravelSignup.WITHDRAWN: 3,
        }
        for event in events:
            event.last_reminder_sent_at = last_reminders.get(event.pk)
            event.competition_rsvp_rows = list(event.competition_rsvps.all())
            event.viewer_needs_action = False
            event.viewer_past_trip_needs_attention = False
            event_signups = list(event.signups.all())
            event.roster_departures = list(event.ordered_departures)
            event.roster_cost_options = list(event.ordered_cost_options)
            event.roster_optional_cost_options = [
                option
                for option in event.roster_cost_options
                if option.organization_id == org.pk and not option.is_required
            ]
            optional_cost_ids = {
                option.pk for option in event.roster_optional_cost_options
            }
            departure_order = {
                departure.pk: index
                for index, departure in enumerate(event.roster_departures)
            }
            event.signup_closed = bool(
                event.signup_deadline and timezone.now() >= event.signup_deadline
            )
            event.signup_deadline_local = (
                timezone.localtime(event.signup_deadline)
                if event.signup_deadline
                else None
            )
            if role == "LeadMentor" and event.is_competition:
                active_program_students = active_students_in_program(
                    self.program, organization=org
                ).order_by(
                    Lower(
                        Coalesce(
                            NullIf("preferred_first_name", Value("")),
                            "legal_first_name",
                        )
                    ),
                    Lower("last_name"),
                    "pk",
                )
                context.setdefault("competition_rsvp_forms", {})[event.pk] = (
                    TravelCompetitionRSVPForm(students=active_program_students)
                )
            active_signups = []
            bulk_edit_rows = []
            for signup in event_signups:
                signup.event = event
                included_costs = signup.approval_costs
                included_cost_ids = {cost.pk for cost in included_costs}
                signup.roster_current_total = signup.total_cost
                signup.roster_included_costs = included_costs
                signup.roster_cost_rows = [
                    {
                        "option": option,
                        "included": option.pk in included_cost_ids,
                    }
                    for option in event.roster_cost_options
                    if option.organization_id == signup.organization_id
                ]
                signup.roster_optional_cost_ids = {
                    cost.pk for cost in included_costs if cost.pk in optional_cost_ids
                }
                signup.travel_readiness_requirements = signup.readiness_requirements
                signup.readiness_action_labels = signup.outstanding_readiness_labels
                signup.roster_missing_requirements = [
                    requirement
                    for requirement in signup.travel_readiness_requirements
                    if requirement["required"]
                    and not requirement["complete"]
                    and not (
                        signup.status == TravelSignup.INTERESTED
                        and requirement["key"] == "guardian_decision"
                    )
                ]
                signup.travel_ready = signup.is_ready_for_travel
                if signup.status in (TravelSignup.INTERESTED, TravelSignup.APPROVED):
                    active_signups.append(signup)
                linked_parents = signup.student.all_parents
                signup.staff_decision_parents = []
                if is_lead and org is not None:
                    signup.staff_decision_parents = [
                        adult
                        for adult in linked_parents
                        if adult.is_parent and adult.organization_id == org.pk
                    ]
                    decisions = _staff_decision_choices(signup)
                    signup.staff_decision_eligible = bool(decisions)
                    needs_permission_acknowledgment = (
                        _staff_decision_requires_permission_acknowledgment(
                            signup, decisions
                        )
                    )
                    if decisions:
                        signup.staff_decision_form = TravelStaffDecisionForm(
                            parents=signup.staff_decision_parents,
                            decisions=decisions,
                            requires_form=needs_permission_acknowledgment,
                        )
                    choices_editable = signup.status in (
                        TravelSignup.INTERESTED,
                        TravelSignup.APPROVED,
                    )
                    if (
                        (choices_editable and event.roster_cost_options)
                        or (choices_editable and event.has_organized_travel)
                        or (decisions and signup.staff_decision_parents)
                    ):
                        signup.bulk_edit_form = TravelSignupBulkEditForm(
                            signup=signup,
                            cost_options=event.roster_cost_options,
                            departures=event.roster_departures,
                            parents=signup.staff_decision_parents,
                            decisions=decisions,
                            choices_editable=choices_editable,
                            departure_enabled=event.has_organized_travel,
                            requires_departure=event.departure_required_for_travel,
                            requires_permission_acknowledgment=(
                                needs_permission_acknowledgment
                            ),
                        )
                        bulk_edit_rows.append(
                            {"signup": signup, "form": signup.bulk_edit_form}
                        )
                eligible_guardians = [
                    adult
                    for adult in linked_parents
                    if adult.login_enabled
                    and adult.email_updates
                    and (adult.personal_email or "").strip()
                ]
                signup.guardian_contact_missing = not eligible_guardians
                signup.reminder_delivery_problems = getattr(
                    signup, "travel_reminder_delivery_problems", []
                )
            event.roster_active_signups = sorted(
                (
                    signup
                    for signup in active_signups
                    if signup.organization_id == org.pk
                    and signup.student.organization_id == org.pk
                ),
                key=lambda signup: (
                    (
                        signup.student.preferred_first_name
                        or signup.student.legal_first_name
                        or ""
                    ).casefold(),
                    (signup.student.last_name or "").casefold(),
                    signup.student_id,
                ),
            )
            event.bulk_edit_rows = sorted(
                bulk_edit_rows,
                key=lambda row: (
                    row["signup"].student.display_name.casefold(),
                    row["signup"].student_id,
                ),
            )
            event.signup_status_groups = []
            ordered_signups = sorted(
                event_signups,
                key=lambda signup: (
                    signup_status_order.get(signup.status, 4),
                    departure_order.get(signup.departure_id, len(departure_order)),
                    (
                        signup.student.preferred_first_name
                        or signup.student.legal_first_name
                        or ""
                    ).casefold(),
                    (signup.student.last_name or "").casefold(),
                    signup.student_id,
                ),
            )
            status_group = None
            departure_group = None
            for signup in ordered_signups:
                if status_group is None or status_group["grouper"] != signup.status:
                    status_group = {
                        "grouper": signup.status,
                        "list": [],
                        "departure_groups": [],
                    }
                    event.signup_status_groups.append(status_group)
                    departure_group = None
                if (
                    departure_group is None
                    or departure_group["grouper"] != signup.departure_id
                ):
                    departure_group = {
                        "grouper": signup.departure_id,
                        "departure": signup.departure,
                        "list": [],
                    }
                    status_group["departure_groups"].append(departure_group)
                departure_group["list"].append(signup)
                status_group["list"].append(signup)

            # Ensure each status group's list is explicitly sorted by display name
            for status_group_obj in event.signup_status_groups:
                status_group_obj["list"].sort(
                    key=lambda signup: (
                        (
                            signup.student.preferred_first_name
                            or signup.student.legal_first_name
                            or ""
                        ).casefold(),
                        (signup.student.last_name or "").casefold(),
                        signup.student_id,
                    )
                )
                # Also sort departure groups within each status group
                for departure_group_obj in status_group_obj["departure_groups"]:
                    departure_group_obj["list"].sort(
                        key=lambda signup: (
                            (
                                signup.student.preferred_first_name
                                or signup.student.legal_first_name
                                or ""
                            ).casefold(),
                            (signup.student.last_name or "").casefold(),
                            signup.student_id,
                        )
                    )
            event.travel_active_signup_count = len(active_signups)
            event.travel_ready_signup_count = sum(
                signup.travel_ready for signup in active_signups
            )
            event.travel_outstanding_signups = sorted(
                (signup for signup in active_signups if not signup.travel_ready),
                key=lambda signup: (
                    signup.student.display_name.casefold(),
                    signup.student_id,
                ),
            )
        events.sort(key=lambda e: (e.start_date or date.max, e.name))
        upcoming_events = [e for e in events if not e.is_past]
        past_events = [e for e in events if e.is_past]
        past_events.sort(key=lambda e: (e.start_date or date.min, e.name), reverse=True)

        context["upcoming_events"] = upcoming_events
        context["past_events"] = past_events
        context["can_manage"] = False
        context["viewer_is_mentor"] = user_is_mentor_or_lead(user, org=org)
        context["viewer_is_parent"] = user_is_parent(user, org=org)

        # Trip details are editable by mentors when configured; trip rosters
        # and deletion remain Lead-Mentor-only.
        context["is_lead"] = is_lead
        context["can_manage"] = is_lead
        context["can_view_student_signups"] = is_lead or role == "Mentor"
        can_edit = is_lead or (
            role == "Mentor"
            and can_user_write(user, "travel_details", self.program, org=org)
        )
        context["can_edit"] = can_edit
        context["can_add"] = can_edit
        context["staff_signup_forms"] = (
            self._staff_forms(upcoming_events) if is_lead else {}
        )
        context["mentor_staff_forms"] = (
            {
                event.id: TravelMentorStaffSignupForm(
                    program=self.program,
                    event=event,
                    departures=event.departures.all(),
                    prefix=f"mentor-{event.id}",
                )
                for event in upcoming_events
            }
            if is_lead
            else {}
        )

        # ── Student view ─────────────────────────────────────────────────────
        viewer_student = None
        local_child_ids = set()
        if role == "Student":
            try:
                student = user.student_profile
            except Student.DoesNotExist:
                student = None
            viewer_student = student
            if student is not None:
                org = getattr(self.request, "organization", None)
                signups = list(
                    _local_travel_signups(org, self.program)
                    .filter(student=student, event_id__in=event_ids)
                    .select_related("student", "event", "departure", "approved_by")
                    .prefetch_related(
                        "cost_items",
                        _current_signed_forms(org),
                        _outdated_signed_forms(org),
                    )
                )
                for signup in signups:
                    signup.readiness_action_labels = signup.outstanding_readiness_labels
                signup_by_event = {s.event_id: s for s in signups}
                context["my_events"] = [
                    e for e in upcoming_events if e.id in signup_by_event
                ]
                context["other_events"] = [
                    e for e in upcoming_events if e.id not in signup_by_event
                ]
                context["signup_by_event"] = signup_by_event
                competition_rsvps = (
                    TravelCompetitionRSVP.objects.for_organization(org)
                    .filter(
                        organization=org,
                        event__program=self.program,
                        event__organization=org,
                        event_id__in=event_ids,
                        student=student,
                        student__organization=org,
                    )
                    .select_related("event")
                )
                context["competition_rsvp_by_event"] = {
                    rsvp.event_id: rsvp for rsvp in competition_rsvps
                }
                context["signup_forms"] = self._signup_forms(
                    [e for e in upcoming_events if e.id not in signup_by_event]
                )
                context["signup_edit_forms"] = self._signup_edit_forms(
                    [
                        signup
                        for signup in signups
                        if signup.status
                        in (TravelSignup.INTERESTED, TravelSignup.APPROVED)
                        and not signup.event.is_past
                    ]
                )
                context["can_sign_up"] = True
            else:
                context["signup_by_event"] = {}

        # ── Parent view (approvals live here) ────────────────────────────────
        try:
            adult = user.adult_profile
        except Exception:
            adult = None
        if (
            adult is not None
            and user_is_parent(user, org=org)
            and adult.organization_id == org.pk
        ):
            parent_rows = []
            local_child_ids = set(
                AdultStudentRelationship.objects.for_organization(org)
                .filter(adult=adult, student__organization=org)
                .values_list("student_id", flat=True)
            )
            active_child_ids = set(
                active_students_in_program(self.program, organization=org)
                .filter(pk__in=local_child_ids)
                .values_list("pk", flat=True)
            )
            signup_child_ids = set(
                _parent_signup_students(user, org, self.program).values_list(
                    "pk", flat=True
                )
            )
            competition_rsvps_by_student = {}
            for rsvp in (
                TravelCompetitionRSVP.objects.for_organization(org)
                .filter(
                    organization=org,
                    event__program=self.program,
                    event__organization=org,
                    event_id__in=event_ids,
                    student_id__in=active_child_ids,
                    student__organization=org,
                )
                .select_related("event")
            ):
                competition_rsvps_by_student.setdefault(rsvp.student_id, {})[
                    rsvp.event_id
                ] = rsvp
            children = [
                child for child in adult.all_students() if child.pk in local_child_ids
            ]
            children.sort(
                key=lambda s: (
                    (s.preferred_first_name or s.legal_first_name or "").lower(),
                    (s.last_name or "").lower(),
                )
            )
            signups_by_student = {}
            signups = (
                _local_travel_signups(org, self.program)
                .filter(student_id__in=local_child_ids, event_id__in=event_ids)
                .select_related("student", "event", "departure", "approved_by")
                .prefetch_related(
                    "cost_items",
                    Prefetch(
                        "event__cost_options",
                        queryset=TravelCostOption.objects.for_organization(org).filter(
                            event__organization=org
                        ),
                    ),
                    _current_signed_forms(org),
                    _outdated_signed_forms(org),
                )
            )
            for signup in signups:
                signup.readiness_action_labels = signup.outstanding_readiness_labels
                signups_by_student.setdefault(signup.student_id, []).append(signup)
            for child in children:
                signups = signups_by_student.get(child.pk, [])
                signup_by_event = {s.event_id: s for s in signups}
                pending = [s for s in signups if s.status == TravelSignup.INTERESTED]
                parent_rows.append(
                    {
                        "student": child,
                        "signups": signups,
                        "signup_by_event": signup_by_event,
                        "pending": pending,
                        "competition_rsvp_by_event": competition_rsvps_by_student.get(
                            child.pk, {}
                        ),
                        "can_respond_to_competitions": child.pk in active_child_ids,
                        "can_manage_signup": child.pk in signup_child_ids,
                    }
                )
            context["parent_rows"] = parent_rows
            context["parent_has_pending"] = any(r["pending"] for r in parent_rows)

        # ── Mentor / lead mentor view ────────────────────────────────────────
        if user_is_mentor_or_lead(user, org=org) and adult is not None:
            mentor_signups = list(
                TravelMentorSignup.objects.for_organization(org)
                .filter(
                    adult=adult,
                    adult__organization=org,
                    event__organization=org,
                    event__program=self.program,
                    event_id__in=event_ids,
                )
                .select_related("event", "departure")
            )
            context["my_mentor_signups"] = mentor_signups
            context["mentor_signup_event_ids"] = {s.event_id for s in mentor_signups}

        # ── Parent chaperones ─────────────────────────────────────────────────
        context.update(
            self._chaperone_context(adult, is_lead, upcoming_events, event_ids)
        )

        for event in events:
            active_student_ids = {
                signup.student_id
                for signup in event.signups.all()
                if signup.status in (TravelSignup.INTERESTED, TravelSignup.APPROVED)
            }
            adult_is_local = adult is not None and adult.organization_id == org.pk
            adult_travels = adult_is_local and (
                (
                    role == "Mentor"
                    and any(
                        signup.adult_id == adult.pk
                        for signup in event.mentor_signups.all()
                    )
                )
                or (
                    context["viewer_is_parent"]
                    and any(
                        signup.adult_id == adult.pk
                        for signup in event.parent_chaperones.all()
                    )
                )
            )
            event.can_view_travel_arrangements = bool(
                is_lead
                or (
                    viewer_student is not None
                    and viewer_student.organization_id == org.pk
                    and viewer_student.pk in active_student_ids
                )
                or (
                    context["viewer_is_parent"]
                    and adult_is_local
                    and bool(active_student_ids.intersection(local_child_ids))
                )
                or adult_travels
            )

            if is_lead:
                needs_action = bool(event.travel_outstanding_signups)
            elif role == "Student":
                signup = context.get("signup_by_event", {}).get(event.pk)
                needs_action = bool(signup and signup.readiness_action_labels)
            elif context["viewer_is_parent"]:
                parent_signups = [
                    row["signup_by_event"].get(event.pk)
                    for row in context.get("parent_rows", [])
                ]
                needs_action = any(
                    signup is not None and signup.readiness_action_labels
                    for signup in parent_signups
                )
            else:
                needs_action = False
            event.viewer_needs_action = needs_action and not event.is_past
            event.viewer_past_trip_needs_attention = needs_action and event.is_past

        context["past_trip_attention_count"] = sum(
            event.viewer_past_trip_needs_attention for event in past_events
        )

        return context


class TravelInlineFormsetsMixin:
    """Handle the departures and cost-options inline formsets on one form."""

    def get_inline_formset_querysets(self):
        organization = getattr(self.request, "organization", None)
        if organization is None or self.object is None:
            return TravelDeparture.objects.none(), TravelCostOption.objects.none()
        return (
            TravelDeparture.objects.for_organization(organization).filter(
                event=self.object,
                event__organization=organization,
            ),
            TravelCostOption.objects.for_organization(organization).filter(
                event=self.object,
                event__organization=organization,
            ),
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        departure_queryset, cost_queryset = self.get_inline_formset_querysets()
        if self.request.method == "POST":
            context["departure_formset"] = TravelDepartureFormSet(
                self.request.POST,
                instance=self.object,
                prefix="departures",
                queryset=departure_queryset,
            )
            context["cost_formset"] = TravelCostOptionFormSet(
                self.request.POST,
                instance=self.object,
                prefix="costs",
                queryset=cost_queryset,
            )
        else:
            context["departure_formset"] = TravelDepartureFormSet(
                instance=self.object,
                prefix="departures",
                queryset=departure_queryset,
            )
            context["cost_formset"] = TravelCostOptionFormSet(
                instance=self.object,
                prefix="costs",
                queryset=cost_queryset,
            )
        return context

    def _update_approved_signup_charges(self, departure_changes=None):
        departure_changes = departure_changes or {}
        organization = self.object.organization
        local_cost_options = TravelCostOption.objects.for_organization(
            organization
        ).filter(
            organization=organization,
            event=self.object,
            event__organization=organization,
        )
        signups = (
            TravelSignup.objects.for_organization(organization)
            .filter(
                event=self.object,
                event__organization=organization,
                event__program=self.program,
                event__program__organization=organization,
                student__organization=organization,
                status=TravelSignup.APPROVED,
            )
            .filter(
                Q(departure__isnull=True)
                | Q(
                    departure__organization=organization,
                    departure__event_id=F("event_id"),
                )
            )
            .select_for_update(of=("self",))
            .select_related("student", "event", "departure")
            .prefetch_related(
                Prefetch("cost_items", queryset=local_cost_options),
                Prefetch("event__cost_options", queryset=local_cost_options),
            )
            .order_by("pk")
        )
        updates = []
        for signup in signups:
            if (
                signup.approved_total is None
                and signup.balance_amount is None
                and signup.pk not in departure_changes
            ):
                continue
            previous_total = (
                signup.balance_amount
                if signup.balance_amount is not None
                else signup.approved_total
            )
            new_total = signup.total_cost
            cost_changed = (
                previous_total != new_total
                if previous_total is not None
                else signup.balance_amount != new_total
            )
            previous_departure = departure_changes.get(signup.pk)
            if not cost_changed and previous_departure is None:
                continue
            approval_reopened = previous_departure is not None or (
                previous_total is not None and new_total > previous_total
            )

            before = {
                "status": signup.status,
                "approved_total": (
                    str(signup.approved_total)
                    if signup.approved_total is not None
                    else None
                ),
                "approved_by_id": signup.approved_by_id,
                "approved_at": (
                    signup.approved_at.isoformat() if signup.approved_at else None
                ),
                "balance_amount": (
                    str(signup.balance_amount)
                    if signup.balance_amount is not None
                    else None
                ),
                "balance_effective_date": (
                    signup.balance_effective_date.isoformat()
                    if signup.balance_effective_date
                    else None
                ),
                "departure_id": signup.departure_id,
            }
            update_fields = []
            if approval_reopened:
                signup.status = TravelSignup.INTERESTED
                signup.approved_by = None
                signup.approval_recorded_by = None
                signup.approved_at = None
                signup.approved_total = None
                update_fields.extend(
                    [
                        "status",
                        "approved_by",
                        "approval_recorded_by",
                        "approved_at",
                        "approved_total",
                    ]
                )
            after = {
                "status": signup.status,
                "approved_total": (
                    str(signup.approved_total)
                    if signup.approved_total is not None
                    else None
                ),
                "approved_by_id": signup.approved_by_id,
                "approved_at": (
                    signup.approved_at.isoformat() if signup.approved_at else None
                ),
                "balance_amount": (
                    str(signup.balance_amount)
                    if signup.balance_amount is not None
                    else None
                ),
                "departure_id": signup.departure_id,
            }
            if cost_changed:
                effective_date = timezone.localdate()
                signup.balance_amount = new_total
                signup.balance_effective_date = effective_date
                update_fields.extend(["balance_amount", "balance_effective_date"])
                after["balance_amount"] = str(new_total)
                after["balance_effective_date"] = effective_date.isoformat()
            if update_fields:
                update_fields.append("updated_at")
                signup.save(update_fields=update_fields)

            audit_event = (
                AuditEvent.TRAVEL_CHARGE_UPDATED
                if cost_changed
                else AuditEvent.TRAVEL_APPROVAL_REOPENED
            )
            log_event(
                event=audit_event,
                resource=signup,
                request=self.request,
                organization=organization,
                before=before,
                after=after,
                notes=(
                    "Travel fee total increased; guardian reapproval is required."
                    if cost_changed and approval_reopened
                    else (
                        "Travel fee total decreased; existing guardian approval remains valid."
                        if cost_changed
                        else "Selected departure details changed; guardian reapproval is required."
                    )
                ),
            )
            update = {
                "signup_id": signup.pk,
                "previous_total": previous_total,
                "new_total": new_total,
                "cost_changed": cost_changed,
                "departure_changed": previous_departure is not None,
                "approval_reopened": approval_reopened,
            }
            if previous_departure is not None:
                update["previous_departure"] = previous_departure
                update["current_departure"] = (
                    signup.departure.display_label
                    if signup.departure_id
                    else "No specific departure"
                )
            updates.append(update)
        return updates

    def _pending_signup_totals(self):
        organization = self.object.organization
        local_cost_options = TravelCostOption.objects.for_organization(
            organization
        ).filter(
            organization=organization,
            event=self.object,
            event__organization=organization,
        )
        signups = (
            TravelSignup.objects.for_organization(organization)
            .filter(
                organization=organization,
                event=self.object,
                event__organization=organization,
                event__program=self.program,
                event__program__organization=organization,
                student__organization=organization,
                status=TravelSignup.INTERESTED,
            )
            .filter(
                Q(departure__isnull=True)
                | Q(
                    departure__organization=organization,
                    departure__event=self.object,
                )
            )
            .select_related("event")
            .prefetch_related(
                Prefetch("cost_items", queryset=local_cost_options),
                Prefetch("event__cost_options", queryset=local_cost_options),
            )
        )
        return {signup.pk: signup.total_cost for signup in signups}

    def form_valid(self, form):
        context = self.get_context_data(form=form)
        departure_formset = context["departure_formset"]
        cost_formset = context["cost_formset"]
        if not departure_formset.is_valid() or not cost_formset.is_valid():
            return self.render_to_response(context)
        is_update = self.object is not None and self.object.pk is not None
        changes = (
            trip_change_summary(form, departure_formset, cost_formset)
            if is_update
            else []
        )
        notification_changes = trip_notification_changes(changes)
        changed_departure_ids = {
            inline_form.instance.pk
            for inline_form in departure_formset.forms
            if inline_form.instance.pk
            and inline_form.has_changed()
            and (
                any(field != "DELETE" for field in inline_form.changed_data)
                or inline_form.cleaned_data.get("DELETE", False)
            )
        }
        with transaction.atomic():
            response = super().form_valid(form)
            pending_totals_before = (
                self._pending_signup_totals() if is_update and changes else {}
            )
            departure_changes = {}
            pending_departure_changes = {}
            if is_update and changed_departure_ids:
                affected_signups = (
                    TravelSignup.objects.for_organization(self.object.organization)
                    .filter(
                        organization=self.object.organization,
                        event=self.object,
                        event__organization=self.object.organization,
                        event__program__organization=self.object.organization,
                        student__organization=self.object.organization,
                        departure_id__in=changed_departure_ids,
                        status__in=(
                            TravelSignup.APPROVED,
                            TravelSignup.INTERESTED,
                        ),
                    )
                    .filter(
                        departure__organization=self.object.organization,
                        departure__event=self.object,
                    )
                    .select_for_update(of=("self",))
                    .select_related("departure")
                    .order_by("pk")
                )
                for signup in affected_signups:
                    previous_label = signup.departure.display_label
                    if signup.status == TravelSignup.APPROVED:
                        departure_changes[signup.pk] = previous_label
                    else:
                        pending_departure_changes[signup.pk] = previous_label
            for formset in (departure_formset, cost_formset):
                formset.instance = self.object
                for inline_form in formset.forms:
                    if (
                        inline_form.instance._state.adding
                        and inline_form.has_changed()
                        and not inline_form.cleaned_data.get("DELETE", False)
                    ):
                        inline_form.instance.organization = self.object.organization
                formset.save()
            signup_updates = (
                self._update_approved_signup_charges(departure_changes)
                if is_update and changes
                else []
            )
            if pending_departure_changes:
                pending_departure_signups = (
                    TravelSignup.objects.for_organization(self.object.organization)
                    .filter(
                        organization=self.object.organization,
                        event=self.object,
                        event__organization=self.object.organization,
                        event__program__organization=self.object.organization,
                        student__organization=self.object.organization,
                        pk__in=pending_departure_changes,
                        status=TravelSignup.INTERESTED,
                    )
                    .select_related("departure")
                    .order_by("pk")
                )
                signup_updates.extend(
                    {
                        "signup_id": signup.pk,
                        "previous_departure": pending_departure_changes[signup.pk],
                        "current_departure": (
                            signup.departure.display_label
                            if signup.departure
                            else "No specific departure"
                        ),
                        "cost_changed": False,
                        "departure_changed": True,
                        "approval_reopened": False,
                    }
                    for signup in pending_departure_signups
                )
            updated_signup_ids = {update["signup_id"] for update in signup_updates}
            pending_totals_after = (
                self._pending_signup_totals() if pending_totals_before else {}
            )
            for signup_id, previous_total in pending_totals_before.items():
                if signup_id in updated_signup_ids:
                    continue
                current_total = pending_totals_after.get(signup_id)
                if current_total is None or current_total == previous_total:
                    continue
                signup_updates.append(
                    {
                        "signup_id": signup_id,
                        "previous_total": previous_total,
                        "new_total": current_total,
                        "cost_changed": True,
                        "departure_changed": False,
                        "approval_reopened": False,
                    }
                )
            if is_update and (notification_changes or signup_updates):
                transaction.on_commit(
                    lambda event_id=self.object.pk, organization_id=self.object.organization_id, changes=notification_changes, signup_updates=signup_updates: _notify_with_warning(
                        self.request,
                        notify_approved_trip_changes,
                        event_id,
                        organization_id,
                        changes,
                        signup_updates=signup_updates,
                    )
                )
        if is_update and (notification_changes or signup_updates):
            messages.info(
                self.request,
                "Trip updated. Email updates are limited to changes affecting trip plans, "
                "permission forms, or an individual student's choices or amount owed.",
            )
        return response


class MentorTripDetailsWritePermissionMixin(UserPassesTestMixin):
    def test_func(self):
        org = getattr(self.request, "organization", None)
        role = get_user_role(self.request.user, org=org)
        if role == "LeadMentor":
            return True
        return role == "Mentor" and can_user_write(
            self.request.user, "travel_details", self.program, org=org
        )

    def handle_no_permission(self):
        if self.request.user.is_authenticated:
            messages.error(
                self.request, "You do not have permission to access that section."
            )
            return redirect("home")
        return super().handle_no_permission()


class TravelEventCreateView(
    LoginRequiredMixin,
    TravelProgramMixin,
    MentorTripDetailsWritePermissionMixin,
    TravelInlineFormsetsMixin,
    CreateView,
):
    model = TravelEvent
    form_class = TravelEventForm
    template_name = "travel/event_form.html"

    def form_valid(self, form):
        form.instance.program = self.program
        form.instance.organization = self.program.organization
        return super().form_valid(form)


class TravelEventUpdateView(
    LoginRequiredMixin,
    TravelProgramMixin,
    MentorTripDetailsWritePermissionMixin,
    TravelInlineFormsetsMixin,
    UpdateView,
):
    model = TravelEvent
    form_class = TravelEventForm
    template_name = "travel/event_form.html"

    def get_queryset(self):
        org = getattr(self.request, "organization", None)
        return TravelEvent.objects.for_organization(org).filter(program=self.program)


class TravelEventDeleteView(
    LoginRequiredMixin, TravelProgramMixin, AuditedDeleteMixin, DeleteView
):
    model = TravelEvent
    template_name = "travel/event_confirm_delete.html"

    def get_queryset(self):
        org = getattr(self.request, "organization", None)
        return TravelEvent.objects.for_organization(org).filter(program=self.program)

    def audit_snapshot(self, obj):
        return {
            "name": obj.name,
            "start_date": str(obj.start_date),
            "end_date": str(obj.end_date),
            "program_id": obj.program_id,
        }

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            event = get_object_or_404(
                self.get_queryset().select_for_update(), pk=kwargs.get("pk")
            )
            departures = list(
                TravelDeparture.objects.select_for_update().filter(event=event)
            )
            cost_options = list(
                TravelCostOption.objects.select_for_update().filter(event=event)
            )
            departure_ids = [departure.pk for departure in departures]
            cost_option_ids = [option.pk for option in cost_options]

            related_signup_ids = set(
                TravelSignup.objects.filter(departure_id__in=departure_ids).values_list(
                    "pk", flat=True
                )
            )
            if cost_option_ids:
                related_signup_ids.update(
                    TravelSignup.objects.filter(
                        cost_items__in=cost_option_ids
                    ).values_list("pk", flat=True)
                )

            signups = list(
                TravelSignup.objects.select_for_update(of=("self",))
                .filter(event=event)
                .select_related(
                    "organization", "student", "event__program", "departure"
                )
            )
            related_signups = list(
                TravelSignup.objects.select_for_update(of=("self",)).filter(
                    pk__in=related_signup_ids
                )
            )
            mentor_signups = list(
                TravelMentorSignup.objects.select_for_update(of=("self",))
                .filter(event=event)
                .select_related(
                    "organization",
                    "adult__user",
                    "adult",
                    "event__program",
                    "departure",
                )
            )
            parent_signups = list(
                TravelParentChaperoneSignup.objects.select_for_update(of=("self",))
                .filter(event=event)
                .select_related(
                    "organization",
                    "adult__user",
                    "adult",
                    "event__program",
                    "departure",
                )
            )
            signed_forms = list(
                TravelSignedPermissionForm.objects.select_for_update(of=("self",))
                .filter(signup__event=event)
                .select_related("signup__student", "signup__event__program")
            )
            approval_snapshots = list(
                TravelReapprovalSnapshot.objects.select_for_update().filter(
                    signup__event=event
                )
            )
            has_foreign_records = any(
                row.organization_id != event.organization_id
                for row in [
                    *departures,
                    *cost_options,
                    *signups,
                    *related_signups,
                    *mentor_signups,
                    *parent_signups,
                    *signed_forms,
                    *approval_snapshots,
                ]
            ) or any(
                row.signup.organization_id != event.organization_id
                or row.signup.student.organization_id != event.organization_id
                or row.signup.event.program_id is None
                or row.signup.event.program.organization_id != event.organization_id
                for row in signed_forms
            )
            if has_foreign_records:
                messages.error(
                    request,
                    "This trip cannot be deleted because related records need review.",
                )
                return redirect("travel:event_list", program_id=self.program.id)

            self.object = event
            signed_files = [
                (row.file.storage, row.file.name) for row in signed_forms if row.file
            ]
            for _, name in signed_files:
                if (
                    TravelSignedPermissionForm.objects.filter(file=name)
                    .exclude(pk__in=[row.pk for row in signed_forms])
                    .exists()
                ):
                    messages.error(
                        request,
                        "This trip cannot be deleted because related records need review.",
                    )
                    return redirect("travel:event_list", program_id=self.program.id)
            cancellation_notice = build_trip_cancellation_notice(
                event,
                signups,
                mentor_signups,
                parent_signups,
            )
            transaction.on_commit(
                lambda notice=cancellation_notice: _notify_with_warning(
                    request, notify_trip_cancelled, notice
                )
            )
            return super().post(request, *args, **kwargs)

    def dispatch(self, request, *args, **kwargs):
        org = getattr(request, "organization", None)
        self.program = get_object_or_404(
            Program.objects.for_organization(org), pk=kwargs.get("program_id")
        )
        if not self.program.features.filter(key="travel").exists():
            raise Http404("Travel is not enabled for this program.")
        obj = self.get_object()
        if not can_user_delete(request.user, "travel", obj, org=org):
            messages.error(request, "You do not have permission to delete this trip.")
            return redirect("travel:event_list", program_id=self.program.id)
        return super(TravelProgramMixin, self).dispatch(request, *args, **kwargs)


class TravelSignupView(LoginRequiredMixin, TravelProgramMixin, View):
    """Create a student signup ('interested').

    Students and linked parents sign up for themselves or their children;
    Lead Mentors can add an active student after a conversation. Guardian
    approval remains a separate action.
    """

    def post(self, request, program_id, pk):
        org = getattr(request, "organization", None)
        event = get_object_or_404(
            TravelEvent.objects.for_organization(org), pk=pk, program=self.program
        )
        if event.is_past:
            messages.error(request, "This trip has already ended.")
            return redirect("travel:event_list", program_id=self.program.id)
        if event.is_competition:
            messages.error(
                request,
                "Use the competition attendance response to sign up for this event.",
            )
            return redirect("travel:event_list", program_id=self.program.id)

        student = self._resolve_student(request)
        if student is None:
            return redirect("travel:event_list", program_id=self.program.id)
        existing = (
            TravelSignup.objects.for_organization(org)
            .filter(student=student, event=event)
            .first()
        )
        if existing:
            if existing.status in (TravelSignup.DECLINED, TravelSignup.WITHDRAWN):
                messages.info(
                    request,
                    "This signup is no longer active; use the sign-up-again or "
                    "reconsider action instead.",
                )
            else:
                messages.info(
                    request, "This student is already signed up for this trip."
                )
            return redirect("travel:event_list", program_id=self.program.id)

        if (
            event.signup_deadline
            and timezone.now() >= event.signup_deadline
            and get_user_role(request.user, org=org) != "LeadMentor"
        ):
            messages.error(
                request,
                "The signup deadline has passed. Contact a lead mentor.",
            )
            return redirect("travel:event_list", program_id=self.program.id)

        choices = self._validated_choices(event, request.POST)
        if choices is None:
            messages.error(request, "Choose valid travel options for this trip.")
            return redirect("travel:event_list", program_id=self.program.id)
        departure, cost_items = choices

        signup = TravelSignup(
            student=student, event=event, departure=departure, organization=org
        )
        try:
            with transaction.atomic():
                signup.save()
                signup.cost_items.set(cost_items)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "Travel signup could not be saved (event_id=%s, error_type=%s).",
                event.pk,
                type(exc).__name__,
            )
            messages.error(
                request,
                "Could not complete signup. Please try again or contact a lead mentor.",
            )
        else:
            messages.success(request, f"{student} is signed up for {event.name}.")
            transaction.on_commit(
                lambda: _notify_signup_created_after_commit(request, signup)
            )

        return redirect("travel:event_list", program_id=self.program.id)

    def _resolve_student(self, request):
        """Return the Student this request signs up. None means the request was
        rejected (an error message was already added). Lead Mentors add any
        active student, parents select a linked child, and students sign up
        for themselves."""
        org = getattr(request, "organization", None)
        if get_user_role(request.user, org=org) == "LeadMentor":
            student_id = request.POST.get("student")
            if not student_id:
                return None
            student = (
                active_students_in_program(self.program, organization=org)
                .filter(pk=student_id)
                .first()
            )
            if student is None:
                messages.error(
                    request,
                    "That student is not an active student of this program.",
                )
            return student
        if request.POST.get("student") and user_is_parent(request.user, org=org):
            try:
                student_id = int(request.POST["student"])
                student = (
                    _parent_signup_students(request.user, org, self.program)
                    .filter(pk=student_id)
                    .first()
                )
            except (ValueError, OverflowError):
                student = None
            if student is None:
                messages.error(request, "That student is not eligible for signup.")
            return student
        student = (
            active_students_in_program(self.program, organization=org)
            .filter(user=request.user)
            .first()
        )
        if student is None:
            messages.error(
                request,
                "Only active students in this program can sign up for trips.",
            )
        return student

    def _validated_choices(self, event, post):
        organization = event.organization
        departures = TravelDeparture.objects.for_organization(organization).filter(
            event=event,
            event__organization=organization,
        )
        if not event.has_organized_travel:
            departures = departures.none()
        cost_options = TravelCostOption.objects.for_organization(organization).filter(
            event=event,
            event__organization=organization,
        )
        form = TravelSignupForm(
            post,
            instance=TravelSignup(event=event, organization=organization),
            departures=departures,
            cost_options=cost_options,
            requires_departure=event.departure_required_for_travel,
            departure_enabled=event.has_organized_travel,
        )
        if not form.is_valid():
            return None
        departure = form.cleaned_data.get("departure")
        if departure is None and departures.count() == 1:
            departure = departures.first()
        return (
            departure,
            list(form.cleaned_data.get("cost_items", [])),
        )


class TravelCompetitionRSVPView(LoginRequiredMixin, TravelProgramMixin, View):
    """Record a student's competition attendance separately from approval."""

    def post(self, request, program_id, pk):
        organization = getattr(request, "organization", None)
        event = get_object_or_404(
            TravelEvent.objects.for_organization(organization),
            pk=pk,
            program=self.program,
            is_competition=True,
        )
        student = self._resolve_student(request, event, organization)
        if student is None:
            messages.error(
                request, "You do not have permission to update this response."
            )
            return redirect("travel:event_list", program_id=self.program.id)

        response = request.POST.get("response")
        if response not in TravelCompetitionRSVP.Response.values:
            messages.error(request, "Choose whether the student is attending.")
            return redirect("travel:event_list", program_id=self.program.id)

        notify = False
        with transaction.atomic():
            event = get_object_or_404(
                TravelEvent.objects.for_organization(organization).select_for_update(),
                pk=pk,
                program=self.program,
                is_competition=True,
            )
            signup = (
                _local_travel_signups(organization, self.program)
                .select_for_update(of=("self",))
                .filter(event=event, student=student)
                .first()
            )
            if (
                TravelCompetitionRSVP.objects.filter(event=event, student=student)
                .exclude(organization=organization)
                .exists()
            ):
                messages.error(
                    request,
                    "This response needs organization review before it can be changed.",
                )
                return redirect("travel:event_list", program_id=self.program.id)
            active_signup = signup and signup.status in (
                TravelSignup.INTERESTED,
                TravelSignup.APPROVED,
            )
            is_lead = get_user_role(request.user, org=organization) == "LeadMentor"
            if (
                response == TravelCompetitionRSVP.YES
                and event.is_past
                and not active_signup
            ):
                messages.error(request, "This competition has already ended.")
                return redirect("travel:event_list", program_id=self.program.id)
            if (
                response == TravelCompetitionRSVP.YES
                and event.signup_deadline
                and timezone.now() >= event.signup_deadline
                and not is_lead
                and not active_signup
            ):
                messages.error(
                    request,
                    "The signup deadline has passed. Contact a lead mentor to be added.",
                )
                return redirect("travel:event_list", program_id=self.program.id)

            if response == TravelCompetitionRSVP.YES and not active_signup:
                choices = TravelSignupView()._validated_choices(event, request.POST)
                if choices is None:
                    messages.error(
                        request, "Choose valid travel options for this event."
                    )
                    return redirect("travel:event_list", program_id=self.program.id)
                departure, cost_items = choices
                if signup is None:
                    signup = TravelSignup(
                        organization=organization,
                        event=event,
                        student=student,
                        departure=departure,
                    )
                    signup.save()
                else:
                    if not signup.can_be_signed_up_again:
                        messages.error(request, "This signup cannot be reactivated.")
                        return redirect("travel:event_list", program_id=self.program.id)
                    signup.rejoin()
                    if event.has_organized_travel:
                        signup.departure = departure
                    signup.save()
                signup.cost_items.set(cost_items)
            elif (
                response == TravelCompetitionRSVP.NO
                and active_signup
                and signup.can_be_withdrawn
            ):
                signup.withdraw()
                signup.save()

            rsvp = (
                TravelCompetitionRSVP.objects.for_organization(organization)
                .select_for_update()
                .filter(event=event, student=student)
                .first()
            )
            notify = rsvp is None or rsvp.response != response
            if rsvp is None:
                rsvp = TravelCompetitionRSVP(
                    organization=organization,
                    event=event,
                    student=student,
                )
            rsvp.response = response
            rsvp.responded_by = request.user
            rsvp.save()

        if notify:
            transaction.on_commit(
                lambda: _notify_with_warning(
                    request,
                    notify_competition_rsvp,
                    event.pk,
                    student.pk,
                    response,
                    organization.pk,
                )
            )
        messages.success(
            request,
            f"{student.display_name}'s response for {event.name} was saved.",
        )
        return redirect("travel:event_list", program_id=self.program.id)

    def _resolve_student(self, request, event, organization):
        role = get_user_role(request.user, org=organization)
        active_students = active_students_in_program(
            self.program, organization=organization
        )
        if role == "LeadMentor":
            student_id = request.POST.get("student")
            return active_students.filter(pk=student_id).first() if student_id else None
        if role == "Student":
            return active_students.filter(user=request.user).first()
        if not user_is_parent(request.user, org=organization):
            return None
        try:
            adult = request.user.adult_profile
        except Exception:
            return None
        if adult.organization_id != organization.pk or not adult.is_parent:
            return None
        student = active_students.filter(pk=request.POST.get("student")).first()
        if student is None:
            return None
        return (
            student
            if AdultStudentRelationship.objects.for_organization(organization)
            .filter(
                organization=organization,
                adult=adult,
                student=student,
                student__organization=organization,
            )
            .exists()
            else None
        )


def _save_signup_choices(
    request,
    signup,
    organization,
    selected_departure,
    selected_costs,
    *,
    no_change_message,
    success_message,
    charge_audit_notes,
    show_messages=True,
    previous_departure=_UNSET_DEPARTURE,
):
    if previous_departure is _UNSET_DEPARTURE:
        previous_departure = signup.departure
    previous_costs = list(
        signup.cost_items.filter(
            organization=organization, event=signup.event
        ).order_by("sort_order", "pk")
    )
    previous_optional_ids = {
        option.pk for option in previous_costs if not option.is_required
    }
    selected_optional_ids = {
        option.pk for option in selected_costs if not option.is_required
    }
    if getattr(previous_departure, "pk", None) == getattr(
        selected_departure, "pk", None
    ) and (previous_optional_ids == selected_optional_ids):
        if show_messages:
            messages.info(request, no_change_message)
        return False

    previous_total = signup.total_cost
    previous_charge = (
        signup.balance_amount
        if signup.balance_amount is not None
        else signup.approved_total
    )
    previous_total_for_notice = (
        previous_charge if previous_charge is not None else previous_total
    )
    was_approved = signup.status == TravelSignup.APPROVED
    departure_changed = getattr(previous_departure, "pk", None) != getattr(
        selected_departure, "pk", None
    )
    before = {
        "status": signup.status,
        "approved_total": (
            str(signup.approved_total) if signup.approved_total is not None else None
        ),
        "approved_by_id": signup.approved_by_id,
        "approved_at": signup.approved_at.isoformat() if signup.approved_at else None,
        "balance_amount": (
            str(signup.balance_amount) if signup.balance_amount is not None else None
        ),
        "balance_effective_date": (
            signup.balance_effective_date.isoformat()
            if signup.balance_effective_date
            else None
        ),
    }

    signup.departure = selected_departure
    signup.save(update_fields=["departure", "updated_at"])
    signup.cost_items.set(selected_costs)
    new_total = signup.total_cost
    approval_reopened = was_approved and (
        departure_changed
        or new_total > previous_total
        or (
            new_total == previous_total
            and previous_optional_ids != selected_optional_ids
        )
    )
    if approval_reopened:
        signup.status = TravelSignup.INTERESTED
        signup.approved_by = None
        signup.approval_recorded_by = None
        signup.approved_at = None
        signup.approved_total = None
        signup.save(
            update_fields=[
                "status",
                "approved_by",
                "approval_recorded_by",
                "approved_at",
                "approved_total",
                "updated_at",
            ]
        )

    charge_tracked = was_approved or signup.balance_amount is not None
    charge_changed = charge_tracked and signup.balance_amount != new_total
    if charge_changed:
        effective_date = timezone.localdate()
        signup.balance_amount = new_total
        signup.balance_effective_date = effective_date
        signup.save(
            update_fields=["balance_amount", "balance_effective_date", "updated_at"]
        )
        log_event(
            event=AuditEvent.TRAVEL_CHARGE_UPDATED,
            resource=signup,
            request=request,
            organization=organization,
            before=before,
            after={
                "status": signup.status,
                "approved_total": (
                    str(signup.approved_total)
                    if signup.approved_total is not None
                    else None
                ),
                "approved_by_id": signup.approved_by_id,
                "approved_at": (
                    signup.approved_at.isoformat() if signup.approved_at else None
                ),
                "balance_amount": str(new_total),
                "balance_effective_date": effective_date.isoformat(),
            },
            notes=(
                charge_audit_notes
                if approval_reopened
                else "Travel total decreased; existing guardian approval remains valid."
            ),
        )
    elif approval_reopened:
        log_event(
            event=AuditEvent.TRAVEL_APPROVAL_REOPENED,
            resource=signup,
            request=request,
            organization=organization,
            before=before,
            after={
                "status": signup.status,
                "approved_total": None,
                "approved_by_id": None,
                "approved_at": None,
                "balance_amount": (
                    str(signup.balance_amount)
                    if signup.balance_amount is not None
                    else None
                ),
                "departure_id": signup.departure_id,
            },
            notes=(
                "Travel choices changed without changing the amount; "
                "guardian reapproval is required."
            ),
        )

    previous_cost_labels = [option.name for option in previous_costs]
    selected_cost_labels = [option.name for option in selected_costs]
    previous_departure_label = (
        previous_departure.display_label
        if previous_departure
        else "No specific departure"
    )
    selected_departure_label = (
        selected_departure.display_label
        if selected_departure
        else "No specific departure"
    )
    transaction.on_commit(
        lambda: _notify_with_warning(
            request,
            notify_signup_choices_updated,
            signup.pk,
            organization.pk,
            previous_departure_label,
            selected_departure_label,
            previous_cost_labels,
            selected_cost_labels,
            previous_total_for_notice,
            new_total,
            approval_reopened=approval_reopened,
        )
    )
    if show_messages:
        if was_approved and not approval_reopened and new_total < previous_total:
            messages.success(
                request,
                "Trip choices updated. The total decreased; existing guardian approval remains valid.",
            )
        else:
            messages.success(request, success_message)
    return True


class TravelSignupEditView(LoginRequiredMixin, TravelProgramMixin, View):
    """Let students and linked parents update active trip choices."""

    def post(self, request, program_id, pk):
        organization = getattr(request, "organization", None)
        student_ids = _parent_signup_students(
            request.user, organization, self.program
        ).values("pk")
        allowed_students = Q(student_id__in=student_ids)
        if get_user_role(request.user, org=organization) == "Student":
            own_students = active_students_in_program(
                self.program, organization=organization
            ).filter(user=request.user, organization=organization)
            allowed_students |= Q(student_id__in=own_students.values("pk"))

        signup_queryset = _local_travel_signups(organization, self.program).filter(
            allowed_students,
            status__in=(TravelSignup.INTERESTED, TravelSignup.APPROVED),
        )
        with transaction.atomic():
            signup = get_object_or_404(
                signup_queryset.select_for_update(of=("self",)).select_related(
                    "event", "event__program", "departure"
                ),
                pk=pk,
            )
            if signup.event.is_past:
                messages.error(request, "This trip has already ended.")
                return redirect("travel:event_list", program_id=self.program.id)
            if (
                signup.event.signup_deadline
                and timezone.now() >= signup.event.signup_deadline
            ):
                messages.error(
                    request,
                    "The signup deadline has passed. Contact a lead mentor to change your choices.",
                )
                return redirect("travel:event_list", program_id=self.program.id)
            if signup.cost_items.exclude(
                organization=organization, event=signup.event
            ).exists():
                messages.error(
                    request,
                    "This signup has cost records that require organization review.",
                )
                return redirect("travel:event_list", program_id=self.program.id)

            departures = TravelDeparture.objects.for_organization(organization).filter(
                event=signup.event,
                event__organization=organization,
            )
            cost_options = TravelCostOption.objects.for_organization(
                organization
            ).filter(event=signup.event, event__organization=organization)
            previous_departure = signup.departure
            form = TravelSignupForm(
                request.POST,
                instance=signup,
                departures=departures,
                cost_options=cost_options,
                requires_departure=signup.event.departure_required_for_travel,
                departure_enabled=signup.event.has_organized_travel,
            )
            if not form.is_valid():
                messages.error(request, "Choose valid travel options for this trip.")
                return redirect("travel:event_list", program_id=self.program.id)

            selected_costs = list(form.cleaned_data["cost_items"])
            selected_departure = form.cleaned_data.get("departure", signup.departure)
            _save_signup_choices(
                request,
                signup,
                organization,
                selected_departure,
                selected_costs,
                no_change_message="Your trip choices have not changed.",
                success_message="Your trip choices were updated.",
                charge_audit_notes="Student travel choices changed the current trip charge.",
                previous_departure=previous_departure,
            )
        return redirect("travel:event_list", program_id=self.program.id)


class TravelSignupCostUpdateView(
    LoginRequiredMixin, TravelProgramMixin, LeadMentorRequiredMixin, View
):
    """Let a Lead Mentor update active signup activities without changing departure."""

    def post(self, request, program_id, pk):
        organization = getattr(request, "organization", None)
        signup_queryset = _local_travel_signups(organization, self.program).filter(
            status__in=(TravelSignup.INTERESTED, TravelSignup.APPROVED)
        )
        with transaction.atomic():
            signup = get_object_or_404(
                signup_queryset.select_for_update(of=("self",)).select_related(
                    "event", "event__program", "departure"
                ),
                pk=pk,
            )
            if signup.event.is_past:
                messages.error(request, "This trip has already ended.")
                return redirect("travel:event_list", program_id=self.program.id)
            if signup.cost_items.exclude(
                organization=organization, event=signup.event
            ).exists():
                messages.error(
                    request,
                    "This signup has cost records that require organization review.",
                )
                return redirect("travel:event_list", program_id=self.program.id)

            cost_options = TravelCostOption.objects.for_organization(
                organization
            ).filter(event=signup.event, event__organization=organization)
            form = TravelSignupCostForm(request.POST, cost_options=cost_options)
            if not form.is_valid():
                messages.error(request, "Choose valid activities for this trip.")
                return redirect("travel:event_list", program_id=self.program.id)

            _save_signup_choices(
                request,
                signup,
                organization,
                signup.departure,
                list(form.cleaned_data["cost_items"]),
                no_change_message="The student's activity selections have not changed.",
                success_message="The student's activity selections were updated.",
                charge_audit_notes="Lead Mentor changed a student's travel costs.",
            )
        return redirect("travel:event_list", program_id=self.program.id)


class TravelSignupCostBulkUpdateView(
    LoginRequiredMixin, TravelProgramMixin, LeadMentorRequiredMixin, View
):
    """Let a Lead Mentor update optional activities for one trip roster."""

    def post(self, request, program_id, pk):
        organization = getattr(request, "organization", None)
        signup_ids = request.POST.getlist("signup_ids")
        if not signup_ids or len(signup_ids) != len(set(signup_ids)):
            messages.error(request, "Select valid student signups to update.")
            return redirect("travel:event_list", program_id=self.program.id)

        updated_count = 0
        with transaction.atomic():
            event = get_object_or_404(
                TravelEvent.objects.for_organization(organization)
                .select_for_update()
                .filter(program=self.program, program__organization=organization),
                pk=pk,
                organization=organization,
            )
            if event.is_past:
                messages.error(request, "This trip has already ended.")
                return redirect("travel:event_list", program_id=self.program.id)

            signups = list(
                _local_travel_signups(organization, self.program)
                .filter(
                    event=event,
                    pk__in=signup_ids,
                    status__in=(TravelSignup.INTERESTED, TravelSignup.APPROVED),
                )
                .select_for_update(of=("self",))
                .select_related("event", "event__program", "departure")
                .order_by("pk")
            )
            if len(signups) != len(signup_ids):
                messages.error(request, "Select valid student signups for this trip.")
                return redirect("travel:event_list", program_id=self.program.id)

            if any(
                signup.cost_items.exclude(
                    organization=organization, event=event
                ).exists()
                for signup in signups
            ):
                messages.error(
                    request,
                    "A signup has cost records that require organization review.",
                )
                return redirect("travel:event_list", program_id=self.program.id)

            cost_options = TravelCostOption.objects.for_organization(
                organization
            ).filter(event=event, event__organization=organization)
            forms = [
                (
                    signup,
                    TravelSignupCostForm(
                        request.POST,
                        prefix=f"signup-{signup.pk}",
                        cost_options=cost_options,
                    ),
                )
                for signup in signups
            ]
            if not all(form.is_valid() for _, form in forms):
                messages.error(request, "Choose valid activities for each student.")
                return redirect("travel:event_list", program_id=self.program.id)

            for signup, form in forms:
                updated_count += _save_signup_choices(
                    request,
                    signup,
                    organization,
                    signup.departure,
                    list(form.cleaned_data["cost_items"]),
                    no_change_message="",
                    success_message="",
                    charge_audit_notes=(
                        "Lead Mentor changed a student's travel activities in bulk."
                    ),
                    show_messages=False,
                )

        if updated_count:
            messages.success(
                request,
                f"Updated activities for {updated_count} student signup(s). "
                "Increases and same-total activity changes require guardian approval "
                "again; decreases are notice-only.",
            )
        else:
            messages.info(request, "No student activity selections were changed.")
        return redirect("travel:event_list", program_id=self.program.id)


class TravelSignupDepartureView(
    LoginRequiredMixin, TravelProgramMixin, LeadMentorRequiredMixin, View
):
    """Let a Lead Mentor reassign a student's departure and reopen approval."""

    def post(self, request, program_id, pk):
        organization = getattr(request, "organization", None)
        signup_queryset = _local_travel_signups(organization, self.program).filter(
            status__in=(TravelSignup.INTERESTED, TravelSignup.APPROVED)
        )
        with transaction.atomic():
            signup = get_object_or_404(
                signup_queryset.select_for_update(of=("self",)).select_related(
                    "event", "event__program", "departure"
                ),
                pk=pk,
            )
            if signup.event.is_past:
                messages.error(request, "This trip has already ended.")
                return redirect("travel:event_list", program_id=self.program.id)
            if not signup.event.has_organized_travel:
                messages.error(request, "This event does not use organized travel.")
                return redirect("travel:event_list", program_id=self.program.id)

            previous_departure_id = signup.departure_id
            previous_departure = signup.departure
            departures = TravelDeparture.objects.for_organization(organization).filter(
                event=signup.event,
                event__organization=organization,
            )
            form = TravelSignupDepartureForm(
                request.POST,
                instance=signup,
                departures=departures,
                requires_departure=signup.event.departure_required_for_travel,
            )
            if not form.is_valid():
                messages.error(request, "Choose a valid departure for this trip.")
                return redirect("travel:event_list", program_id=self.program.id)

            new_departure = form.cleaned_data["departure"]
            if previous_departure_id == (new_departure.pk if new_departure else None):
                messages.info(request, "The student's departure has not changed.")
                return redirect("travel:event_list", program_id=self.program.id)

            previous_label = (
                previous_departure.display_label
                if previous_departure
                else "No specific departure"
            )
            new_label = (
                new_departure.display_label
                if new_departure
                else "No specific departure"
            )
            signup.departure = new_departure
            update_fields = ["departure", "updated_at"]
            if signup.status == TravelSignup.APPROVED:
                signup.status = TravelSignup.INTERESTED
                signup.approved_by = None
                signup.approval_recorded_by = None
                signup.approved_at = None
                signup.approved_total = None
                update_fields.extend(
                    [
                        "status",
                        "approved_by",
                        "approval_recorded_by",
                        "approved_at",
                        "approved_total",
                    ]
                )
            signup.save(update_fields=update_fields)
            transaction.on_commit(
                lambda signup_id=signup.pk, organization_id=organization.pk, previous_departure=previous_label, selected_departure=new_label: _notify_with_warning(
                    request,
                    notify_signup_departure_changed,
                    signup_id,
                    organization_id,
                    previous_departure,
                    selected_departure,
                )
            )

        messages.success(
            request,
            f"{signup.student}'s departure was updated. Guardian approval is required again.",
        )
        return redirect("travel:event_list", program_id=self.program.id)


def _can_access_signed_permission(user, signup, organization, allow_student=False):
    if user_is_lead_mentor(user, org=organization):
        return True
    if allow_student:
        try:
            student = user.student_profile
        except (Student.DoesNotExist, AttributeError):
            student = None
        if (
            student is not None
            and student.organization_id == getattr(organization, "pk", None)
            and signup.organization_id == getattr(organization, "pk", None)
            and signup.student_id == student.pk
        ):
            return True
    if not user_is_parent(user, org=organization):
        return False
    parent = getattr(user, "adult_profile", None)
    return bool(
        parent
        and parent.is_parent
        and parent.organization_id == organization.pk
        and AdultStudentRelationship.objects.for_organization(organization)
        .filter(
            organization=organization,
            adult=parent,
            student=signup.student,
            student__organization=organization,
        )
        .exists()
    )


class TravelSignedPermissionUploadView(LoginRequiredMixin, TravelProgramMixin, View):
    def post(self, request, program_id, pk):
        organization = getattr(request, "organization", None)
        with transaction.atomic():
            signup = get_object_or_404(
                _local_travel_signups(organization, self.program).select_related(
                    "event", "student"
                ),
                pk=pk,
            )
            if not _can_access_signed_permission(request.user, signup, organization):
                raise Http404
            if not signup.can_be_withdrawn:
                raise Http404
            event = get_object_or_404(
                TravelEvent.objects.for_organization(organization).select_for_update(),
                pk=signup.event_id,
                program=self.program,
            )
            form = TravelSignedPermissionFormUpload(request.POST, request.FILES)
            if (
                not event.requires_permission_form
                or not form.is_valid()
                or form.cleaned_data["form_version"] != event.permission_form_version
            ):
                messages.error(
                    request,
                    "Choose a valid signed form for the current trip form (PDF, JPEG, or PNG, up to 10 MB).",
                )
                return redirect(self.get_success_url())
            TravelSignedPermissionForm.objects.create(
                organization=organization,
                signup=signup,
                form_version=event.permission_form_version,
                file=form.cleaned_data["file"],
                uploaded_by=request.user,
            )
            transaction.on_commit(
                lambda signup_id=signup.pk, organization_id=organization.pk: _notify_with_warning(
                    request,
                    notify_signed_permission_uploaded,
                    signup_id,
                    organization_id,
                )
            )
        messages.success(
            request,
            "Signed permission form uploaded. Approval of the current trip choices is a separate step.",
        )
        return redirect(self.get_success_url())


class TravelSignedPermissionDownloadView(LoginRequiredMixin, TravelProgramMixin, View):
    def get(self, request, program_id, pk):
        organization = getattr(request, "organization", None)
        document = get_object_or_404(
            TravelSignedPermissionForm.objects.for_organization(organization)
            .filter(
                organization=organization,
                signup__in=_local_travel_signups(organization, self.program),
            )
            .select_related("signup__student"),
            pk=pk,
        )
        if not _can_access_signed_permission(
            request.user, document.signup, organization, allow_student=True
        ):
            raise Http404
        response = FileResponse(
            document.file.open("rb"),
            as_attachment=True,
            filename=Path(document.file.name).name,
            content_type="application/octet-stream",
        )
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response


class TravelSignupRejoinView(LoginRequiredMixin, TravelProgramMixin, View):
    """A withdrawn signup can be reactivated to 'interested' by the student or
    a linked parent or Lead Mentor; parents are emailed again for approval."""

    def post(self, request, program_id, pk):
        org = getattr(request, "organization", None)
        with transaction.atomic():
            signup = _locked_local_travel_signup(org, self.program, pk)
            if not self._may_act(request.user, signup, org=org):
                messages.error(request, "You do not have permission to do that.")
                return redirect("travel:event_list", program_id=self.program.id)
            if not signup.can_be_signed_up_again:
                messages.error(request, "This signup cannot be reactivated.")
                return redirect("travel:event_list", program_id=self.program.id)
            if signup.event.is_competition:
                messages.error(
                    request,
                    "Use the competition attendance response to reactivate this signup.",
                )
                return redirect("travel:event_list", program_id=self.program.id)
            if (
                signup.event.signup_deadline
                and timezone.now() >= signup.event.signup_deadline
                and get_user_role(request.user, org=org) != "LeadMentor"
            ):
                messages.error(
                    request,
                    "The signup deadline has passed. Contact a lead mentor.",
                )
                return redirect("travel:event_list", program_id=self.program.id)
            signup.rejoin()
            signup.save()
        transaction.on_commit(
            lambda: _notify_signup_created_after_commit(request, signup)
        )
        messages.success(
            request, f"Reactivated {signup.student}'s signup for {signup.event.name}."
        )
        return redirect("travel:event_list", program_id=self.program.id)

    def _may_act(self, user, signup, org=None):
        role = get_user_role(user, org=org)
        if role == "LeadMentor":
            return True
        student = getattr(user, "student_profile", None)
        if student is not None and student.pk == signup.student_id:
            return True
        return (
            not signup.event.is_past
            and _parent_signup_students(user, org, self.program)
            .filter(pk=signup.student_id)
            .exists()
        )


class TravelSignupWithdrawView(LoginRequiredMixin, TravelProgramMixin, View):
    """Students, linked parents, and Lead Mentors can withdraw a signup."""

    def post(self, request, program_id, pk):
        org = getattr(request, "organization", None)
        with transaction.atomic():
            signup = _locked_local_travel_signup(org, self.program, pk)
            if not self._may_act(request.user, signup, org=org):
                messages.error(request, "You do not have permission to do that.")
                return redirect("travel:event_list", program_id=self.program.id)
            if not signup.can_be_withdrawn:
                messages.error(
                    request, "This signup can't be withdrawn in its current state."
                )
                return redirect("travel:event_list", program_id=self.program.id)
            name = signup.student
            event = signup.event
            signup.withdraw()
            signup.save()
        _notify_with_warning(request, notify_signup_withdrawn, signup)
        messages.info(request, f"{name} is no longer going to {event.name}.")
        return redirect("travel:event_list", program_id=self.program.id)

    def _may_act(self, user, signup, org=None):
        role = get_user_role(user, org=org)
        if role == "LeadMentor":
            return True
        student = getattr(user, "student_profile", None)
        if student is not None and student.pk == signup.student_id:
            return True
        parent = getattr(user, "adult_profile", None)
        return (
            not signup.event.is_competition
            and parent is not None
            and not parent.is_incomplete_application_profile
            and not signup.student.is_incomplete_application_profile
            and _can_access_signed_permission(user, signup, org)
        )


class _ParentSignupActionView(LoginRequiredMixin, TravelProgramMixin, View):
    """Base for approve/decline/undo: the actor must be a parent (guardian) of
    the signup's student. Lead Mentors explicitly cannot approve/decline."""

    def _parent(self, user):
        try:
            return user.adult_profile
        except Exception:
            return None

    def _may_act(self, user, signup):
        organization = getattr(self.request, "organization", None)
        parent = self._parent(user)
        if (
            parent is None
            or organization is None
            or not user_is_parent(user, org=organization)
            or not parent.is_parent
            or parent.organization_id != organization.pk
        ):
            return False
        return (
            AdultStudentRelationship.objects.for_organization(organization)
            .filter(
                organization=organization,
                adult=parent,
                student=signup.student,
                student__organization=organization,
            )
            .exists()
        )


class TravelSignupApproveView(_ParentSignupActionView):
    def post(self, request, program_id, pk):
        org = getattr(request, "organization", None)
        signup = get_object_or_404(
            _local_travel_signups(org, self.program),
            pk=pk,
            event__program=self.program,
        )
        if not self._may_act(request.user, signup):
            messages.error(request, "Only a parent of this student can approve travel.")
            return redirect("travel:event_list", program_id=self.program.id)
        with transaction.atomic():
            event = get_object_or_404(
                TravelEvent.objects.for_organization(org).select_for_update(),
                pk=signup.event_id,
                program=self.program,
            )
            signup = get_object_or_404(
                _local_travel_signups(org, self.program)
                .select_for_update(of=("self",))
                .select_related("event", "departure", "student"),
                pk=pk,
                event=event,
            )
            if not self._may_act(request.user, signup):
                messages.error(
                    request, "Only a parent of this student can approve travel."
                )
                return redirect("travel:event_list", program_id=self.program.id)
            if not signup.can_be_approved:
                messages.error(request, "This signup can't be approved right now.")
                return redirect("travel:event_list", program_id=self.program.id)
            try:
                snapshot = signing.loads(
                    request.POST.get("approval_token", ""), salt="travel.approval"
                )
            except signing.BadSignature:
                snapshot = None
            if snapshot != signup.approval_snapshot:
                messages.error(
                    request,
                    "Trip details changed or the approval page expired. Review the current details before approving.",
                )
                return redirect("travel:event_list", program_id=self.program.id)

            form = TravelApprovalForm(
                request.POST,
                requires_form=signup.needs_permission_acknowledgment,
            )
            if not form.is_valid():
                messages.error(request, form.errors.as_text().strip())
                return redirect("travel:event_list", program_id=self.program.id)

            parent = self._parent(request.user)
            try:
                signup.approve(
                    parent,
                    permission_acknowledged=form.cleaned_data.get(
                        "permission_acknowledged", False
                    ),
                    acknowledged_by=parent.display_name,
                    recorded_by=request.user,
                )
                signup.save()
            except ValidationError as exc:
                messages.error(request, f"Could not approve: {exc}")
                return redirect("travel:event_list", program_id=self.program.id)

        _notify_with_warning(request, notify_signup_approved, signup)
        messages.success(
            request,
            f"Approved {signup.student} for {signup.event.name} at "
            f"${signup.approved_total}.",
        )
        return redirect("travel:event_list", program_id=self.program.id)


class TravelSignupStaffDecisionView(
    LoginRequiredMixin, TravelProgramMixin, LeadMentorRequiredMixin, View
):
    def post(self, request, program_id, pk):
        organization = getattr(request, "organization", None)
        notification = None
        decision_message = ""
        with transaction.atomic():
            signup = _locked_local_travel_signup(organization, self.program, pk)
            decisions = _staff_decision_choices(signup)
            if not decisions:
                messages.error(request, "This parent decision can't be changed now.")
                return redirect("travel:event_list", program_id=self.program.id)

            form = TravelStaffDecisionForm(
                request.POST,
                parents=_local_linked_parents(organization, signup.student),
                decisions=decisions,
                requires_form=_staff_decision_requires_permission_acknowledgment(
                    signup, decisions
                ),
            )
            if not form.is_valid():
                messages.error(request, form.errors.as_text().strip())
                return redirect("travel:event_list", program_id=self.program.id)

            decision = form.cleaned_data["decision"]
            parent = form.cleaned_data["approving_parent"]
            try:
                notification, decision_message = _record_staff_parent_decision(
                    signup,
                    decision,
                    parent,
                    request.user,
                    form.cleaned_data.get("permission_acknowledged", False),
                )
            except ValidationError as exc:
                messages.error(request, f"Could not record the decision: {exc}")
                return redirect("travel:event_list", program_id=self.program.id)

        _notify_with_warning(request, notification, signup)
        if decision == "approve":
            messages.success(request, decision_message)
        else:
            messages.info(request, decision_message)
        return redirect("travel:event_list", program_id=self.program.id)


class TravelEventSignupBulkEditView(
    LoginRequiredMixin, TravelProgramMixin, LeadMentorRequiredMixin, View
):
    def post(self, request, program_id, pk):
        organization = getattr(request, "organization", None)
        decision_notifications = []
        changed_count = 0
        try:
            with transaction.atomic():
                event = get_object_or_404(
                    TravelEvent.objects.for_organization(
                        organization
                    ).select_for_update(),
                    pk=pk,
                    organization=organization,
                    program=self.program,
                    program__organization=organization,
                )
                if event.is_past:
                    messages.error(request, "This trip has already ended.")
                    return redirect("travel:event_list", program_id=self.program.id)

                signups = list(
                    _local_travel_signups(organization, self.program)
                    .filter(
                        event=event,
                        status__in=(
                            TravelSignup.INTERESTED,
                            TravelSignup.APPROVED,
                            TravelSignup.DECLINED,
                        ),
                    )
                    .select_for_update(of=("self",))
                    .select_related("student", "event", "departure")
                )
                if not signups:
                    messages.error(request, "There are no editable student sign-ups.")
                    return redirect("travel:event_list", program_id=self.program.id)

                cost_options = list(
                    TravelCostOption.objects.for_organization(organization)
                    .filter(
                        organization=organization,
                        event=event,
                        event__organization=organization,
                    )
                    .order_by("sort_order", "pk")
                )
                departures = list(
                    TravelDeparture.objects.for_organization(organization)
                    .filter(
                        organization=organization,
                        event=event,
                        event__organization=organization,
                    )
                    .order_by("leave_date", "leave_time", "pk")
                )
                parents_by_student = _local_linked_parents_by_student(
                    organization, [signup.student_id for signup in signups]
                )
                signup_forms = []
                for signup in signups:
                    decisions = _staff_decision_choices(signup)
                    signup_forms.append(
                        (
                            signup,
                            TravelSignupBulkEditForm(
                                request.POST,
                                signup=signup,
                                cost_options=cost_options,
                                departures=departures,
                                parents=parents_by_student.get(signup.student_id, []),
                                decisions=decisions,
                                choices_editable=signup.status
                                in (TravelSignup.INTERESTED, TravelSignup.APPROVED),
                                departure_enabled=event.has_organized_travel,
                                requires_departure=(
                                    event.departure_required_for_travel
                                ),
                                requires_permission_acknowledgment=(
                                    _staff_decision_requires_permission_acknowledgment(
                                        signup, decisions
                                    )
                                ),
                                prefix=f"signup-{signup.pk}",
                            ),
                        )
                    )

                forms_valid = True
                for _signup, form in signup_forms:
                    if not form.is_valid():
                        forms_valid = False
                if not forms_valid:
                    messages.error(
                        request,
                        "No bulk changes were saved. Review the trip choices and "
                        "parent confirmations for each student.",
                    )
                    return redirect("travel:event_list", program_id=self.program.id)

                selected_forms = [
                    (signup, form)
                    for signup, form in signup_forms
                    if form.cleaned_data.get("update_choices")
                    or form.cleaned_data.get("decision")
                ]
                if not selected_forms:
                    messages.info(request, "No bulk changes were selected.")
                    return redirect("travel:event_list", program_id=self.program.id)

                for signup, form in selected_forms:
                    if form.cleaned_data.get("update_choices"):
                        if _save_signup_choices(
                            request,
                            signup,
                            organization,
                            form.cleaned_data.get("departure", signup.departure),
                            form.cleaned_data["cost_items"],
                            no_change_message=(
                                f"{signup.student}'s trip choices have not changed."
                            ),
                            success_message=(
                                f"Updated {signup.student}'s trip choices."
                            ),
                            charge_audit_notes=(
                                "Lead Mentor changed a student's travel costs "
                                "through the roster bulk editor."
                            ),
                        ):
                            changed_count += 1
                    elif form.cleaned_data.get("decision"):
                        notification, _message = _record_staff_parent_decision(
                            signup,
                            form.cleaned_data["decision"],
                            form.cleaned_data["approving_parent"],
                            request.user,
                            form.cleaned_data.get("permission_acknowledged", False),
                        )
                        decision_notifications.append((notification, signup))
                        changed_count += 1
        except ValidationError as exc:
            messages.error(request, f"Bulk changes were not saved: {exc}")
            return redirect("travel:event_list", program_id=self.program.id)

        for notification, signup in decision_notifications:
            _notify_with_warning(request, notification, signup)
        if changed_count:
            messages.success(
                request,
                f"Bulk edits saved for {changed_count} student"
                f"{'s' if changed_count != 1 else ''}.",
            )
        else:
            messages.info(request, "No trip choices changed.")
        return redirect("travel:event_list", program_id=self.program.id)


class TravelSignupDeclineView(_ParentSignupActionView):
    def post(self, request, program_id, pk):
        org = getattr(request, "organization", None)
        with transaction.atomic():
            signup = _locked_local_travel_signup(org, self.program, pk)
            if not self._may_act(request.user, signup):
                messages.error(
                    request, "Only a parent of this student can decline travel."
                )
                return redirect("travel:event_list", program_id=self.program.id)
            if not signup.can_be_declined:
                messages.error(request, "This signup can't be declined right now.")
                return redirect("travel:event_list", program_id=self.program.id)
            signup.decline()
            signup.save()
        _notify_with_warning(request, notify_signup_declined, signup)
        messages.info(request, f"Declined {signup.student} for {signup.event.name}.")
        return redirect("travel:event_list", program_id=self.program.id)


class TravelSignupUndoView(_ParentSignupActionView):
    """Parent rescinds an earlier approve/decline -> back to 'interested'."""

    def post(self, request, program_id, pk):
        org = getattr(request, "organization", None)
        with transaction.atomic():
            signup = _locked_local_travel_signup(org, self.program, pk)
            if not self._may_act(request.user, signup):
                messages.error(
                    request, "Only a parent of this student can update this decision."
                )
                return redirect("travel:event_list", program_id=self.program.id)
            if not signup.can_be_undone:
                messages.error(request, "This decision can't be undone right now.")
                return redirect("travel:event_list", program_id=self.program.id)
            signup.undo_decision()
            signup.save()
        _notify_with_warning(request, notify_signup_decision_undone, signup)
        messages.info(
            request,
            f"Decision for {signup.student} / {signup.event.name} was reset; "
            "it is awaiting approval again.",
        )
        return redirect("travel:event_list", program_id=self.program.id)


class TravelMentorStaffSignupView(
    LoginRequiredMixin, TravelProgramMixin, LeadMentorRequiredMixin, View
):
    """Lead Mentors add another active mentor to a trip."""

    def post(self, request, program_id, pk):
        org = getattr(request, "organization", None)
        event = get_object_or_404(
            TravelEvent.objects.for_organization(org),
            pk=pk,
            program=self.program,
            organization=org,
        )
        if event.is_past:
            messages.error(request, "This trip has already ended.")
            return redirect("travel:event_list", program_id=self.program.id)

        departures = TravelDeparture.objects.for_organization(org).filter(
            event=event,
            event__organization=org,
        )
        form = TravelMentorStaffSignupForm(
            request.POST,
            program=self.program,
            event=event,
            departures=departures,
            departure_enabled=event.has_organized_travel,
            prefix=f"mentor-{event.id}",
        )
        if not form.is_valid():
            messages.error(request, "Choose an active mentor for this trip.")
            return redirect("travel:event_list", program_id=self.program.id)

        adult = form.cleaned_data["adult"]
        if (
            TravelMentorSignup.objects.filter(event=event, adult=adult)
            .exclude(organization=org)
            .exists()
        ):
            messages.error(request, "An existing signup requires organization review.")
            return redirect("travel:event_list", program_id=self.program.id)

        existing_signup = (
            TravelMentorSignup.objects.for_organization(org)
            .filter(event=event, adult=adult)
            .exists()
        )
        if (
            not existing_signup
            and event.signup_deadline
            and timezone.now() >= event.signup_deadline
            and get_user_role(request.user, org=org) != "LeadMentor"
        ):
            messages.error(request, "The signup deadline has passed.")
            return redirect("travel:event_list", program_id=self.program.id)

        departure = form.cleaned_data.get("departure") or _resolve_departure_for_event(
            event, request.POST
        )
        signup, created = TravelMentorSignup.objects.for_organization(
            org
        ).get_or_create(
            organization=org,
            adult=adult,
            event=event,
            defaults={"departure": departure},
        )
        if (
            event.has_organized_travel
            and not created
            and signup.departure_id != (departure.id if departure else None)
        ):
            signup.departure = departure
            signup.save(update_fields=["departure"])
        if created:
            _notify_with_warning(request, notify_mentor_signup_created, signup)
            messages.success(
                request,
                f"{adult.display_name} has been added to {event.name}.",
            )
        return redirect("travel:event_list", program_id=self.program.id)


class TravelMentorSignupView(LoginRequiredMixin, TravelProgramMixin, View):
    """A mentor volunteers to go on the trip."""

    def post(self, request, program_id, pk):
        org = getattr(request, "organization", None)
        event = get_object_or_404(
            TravelEvent.objects.for_organization(org), pk=pk, program=self.program
        )
        if event.is_past:
            messages.error(request, "This trip has already ended.")
            return redirect("travel:event_list", program_id=self.program.id)
        if not user_is_mentor_or_lead(request.user, org=request.organization):
            messages.error(request, "Only mentors can sign up to go on trips.")
            return redirect("travel:event_list", program_id=self.program.id)
        try:
            adult = request.user.adult_profile
        except Exception:
            messages.error(
                request,
                "We couldn't find your mentor profile to sign you up. "
                "Please contact a Lead Mentor.",
            )
            return redirect("travel:event_list", program_id=self.program.id)
        if adult.organization_id != org.pk:
            messages.error(
                request,
                "Your mentor profile does not belong to this organization.",
            )
            return redirect("travel:event_list", program_id=self.program.id)
        if (
            TravelMentorSignup.objects.filter(event=event, adult=adult)
            .exclude(organization=org)
            .exists()
        ):
            messages.error(request, "An existing signup requires organization review.")
            return redirect("travel:event_list", program_id=self.program.id)

        existing_signup = (
            TravelMentorSignup.objects.for_organization(org)
            .filter(event=event, adult=adult)
            .exists()
        )
        if (
            not existing_signup
            and event.signup_deadline
            and timezone.now() >= event.signup_deadline
            and get_user_role(request.user, org=org) != "LeadMentor"
        ):
            messages.error(request, "The signup deadline has passed.")
            return redirect("travel:event_list", program_id=self.program.id)

        departure = _resolve_departure_for_event(event, request.POST)

        signup, created = TravelMentorSignup.objects.for_organization(
            org
        ).get_or_create(
            organization=org,
            adult=adult,
            event=event,
            defaults={"departure": departure},
        )
        if (
            event.has_organized_travel
            and not created
            and signup.departure_id != (departure.id if departure else None)
        ):
            signup.departure = departure
            signup.save(update_fields=["departure"])
        if created:
            messages.success(
                request,
                f"Thanks! You're signed up to go to {event.name}.",
            )
            _notify_with_warning(request, notify_mentor_signup_created, signup)
        else:
            messages.info(
                request,
                f"You are already signed up to go to {event.name}.",
            )
        return redirect("travel:event_list", program_id=self.program.id)


class TravelMentorCancelView(LoginRequiredMixin, TravelProgramMixin, View):
    def post(self, request, program_id, pk):
        org = getattr(request, "organization", None)
        event = get_object_or_404(
            TravelEvent.objects.for_organization(org), pk=pk, program=self.program
        )
        try:
            adult = request.user.adult_profile
            signup = TravelMentorSignup.objects.for_organization(org).get(
                adult=adult, adult__organization=org, event=event
            )
        except Exception:
            messages.error(request, "You are not signed up to go on this trip.")
            return redirect("travel:event_list", program_id=self.program.id)
        log_deletion(
            resource=signup,
            request=request,
            before={"adult": str(signup.adult), "event": event.name},
            notes=f"Mentor cancelled travel signup for '{event.name}'.",
        )
        signup.delete()
        _notify_with_warning(request, notify_mentor_signup_cancelled, signup)
        messages.info(request, f"You're no longer going to {event.name}.")
        return redirect("travel:event_list", program_id=self.program.id)


class TravelMentorDepartureView(
    LoginRequiredMixin, TravelProgramMixin, LeadMentorRequiredMixin, View
):
    """Lead Mentors assign a local trip departure to a mentor signup."""

    def post(self, request, program_id, pk):
        organization = getattr(request, "organization", None)
        with transaction.atomic():
            signup = get_object_or_404(
                TravelMentorSignup.objects.for_organization(organization)
                .filter(
                    Q(departure__isnull=True)
                    | Q(
                        departure__organization=organization,
                        departure__event_id=F("event_id"),
                    )
                )
                .select_for_update(of=("self",))
                .select_related("event", "adult", "departure"),
                pk=pk,
                event__program=self.program,
                event__organization=organization,
                adult__organization=organization,
            )
            if signup.event.is_past:
                messages.error(request, "This trip has already ended.")
                return redirect("travel:event_list", program_id=self.program.id)
            if not signup.event.has_organized_travel:
                messages.error(request, "This event does not use organized travel.")
                return redirect("travel:event_list", program_id=self.program.id)

            departures = TravelDeparture.objects.for_organization(organization).filter(
                event=signup.event,
                event__organization=organization,
            )
            previous_departure_id = signup.departure_id
            form = TravelMentorDepartureForm(
                request.POST,
                instance=signup,
                departures=departures,
                requires_departure=signup.event.departure_required_for_travel,
            )
            if not form.is_valid():
                messages.error(request, "Choose a valid departure for this trip.")
                return redirect("travel:event_list", program_id=self.program.id)

            departure = form.cleaned_data["departure"]
            if previous_departure_id == getattr(departure, "pk", None):
                messages.info(
                    request,
                    f"No departure change was made for {signup.adult.display_name}.",
                )
                return redirect("travel:event_list", program_id=self.program.id)

            signup.departure = departure
            signup.save(update_fields=["departure"])

        departure_label = (
            departure.display_label if departure else "no specific departure"
        )
        messages.success(
            request,
            f"{signup.adult.display_name}'s departure for {signup.event.name} "
            f"was updated to {departure_label}.",
        )
        return redirect("travel:event_list", program_id=self.program.id)


class TravelMentorDriverToggleView(
    LoginRequiredMixin, TravelProgramMixin, LeadMentorRequiredMixin, View
):
    """Lead mentors mark which mentors are driving."""

    def post(self, request, program_id, pk):
        org = getattr(request, "organization", None)
        signup = get_object_or_404(
            TravelMentorSignup.objects.for_organization(org),
            pk=pk,
            event__program=self.program,
            adult__organization=org,
            event__organization=org,
        )
        signup.is_driver = not signup.is_driver
        signup.save(update_fields=["is_driver"])
        messages.success(
            request,
            f"{signup.adult} {'is now marked as a driver' if signup.is_driver else 'is no longer marked as a driver'}.",
        )
        return redirect("travel:event_list", program_id=self.program.id)


class TravelMentorRemoveView(
    LoginRequiredMixin, TravelProgramMixin, LeadMentorRequiredMixin, View
):
    """Lead Mentors remove a mentor from a trip's roster."""

    def post(self, request, program_id, pk):
        org = getattr(request, "organization", None)
        signup = get_object_or_404(
            TravelMentorSignup.objects.for_organization(org).filter(
                Q(departure__isnull=True)
                | Q(departure__organization=org, departure__event_id=F("event_id"))
            ),
            pk=pk,
            event__program=self.program,
            adult__organization=org,
            event__organization=org,
        )
        name, event_name = signup.adult.display_name, signup.event.name
        log_deletion(
            resource=signup,
            request=request,
            before={"adult": str(signup.adult), "event": event_name},
            notes=f"Lead Mentor removed {name} from mentoring '{event_name}'.",
        )
        signup.delete()
        _notify_with_warning(request, notify_mentor_signup_cancelled, signup)
        messages.info(request, f"{name} is no longer going to {event_name}.")
        return redirect("travel:event_list", program_id=self.program.id)


def _resolve_departure_for_event(event, post):
    """Pick the departure for ``post`` (field ``departure``) if it belongs to
    the event; fall back to the single departure when the trip has one."""
    if not event.has_organized_travel:
        return None
    organization = event.organization
    departures = TravelDeparture.objects.for_organization(organization).filter(
        event=event,
        event__organization=organization,
    )
    departure_id = post.get("departure")
    if departure_id:
        departure = departures.filter(pk=departure_id).first()
        if departure is not None:
            return departure
    if departures.count() == 1:
        return departures.first()
    return None


class TravelParentChaperoneSignupView(LoginRequiredMixin, TravelProgramMixin, View):
    """A parent signs up to chaperone a trip, or a Lead Mentor adds a parent.

    Eligibility: the parent must have at least one active student in the trip's
    program. Lead Mentors pass the parent's id via the ``adult`` field; anyone
    else signs up themselves (their linked ``Adult`` is used)."""

    def post(self, request, program_id, pk):
        org = getattr(request, "organization", None)
        event = get_object_or_404(
            TravelEvent.objects.for_organization(org), pk=pk, program=self.program
        )
        if event.is_past:
            messages.error(request, "This trip has already ended.")
            return redirect("travel:event_list", program_id=self.program.id)

        adult = self._resolve_adult(request, event)
        if adult is None:
            return redirect("travel:event_list", program_id=self.program.id)
        if adult.organization_id != org.pk:
            messages.error(request, "That parent isn't eligible to chaperone.")
            return redirect("travel:event_list", program_id=self.program.id)
        if (
            TravelParentChaperoneSignup.objects.filter(event=event, adult=adult)
            .exclude(organization=org)
            .exists()
        ):
            messages.error(request, "An existing signup requires organization review.")
            return redirect("travel:event_list", program_id=self.program.id)

        existing_signup = (
            TravelParentChaperoneSignup.objects.for_organization(org)
            .filter(event=event, adult=adult)
            .exists()
        )
        if (
            not existing_signup
            and event.signup_deadline
            and timezone.now() >= event.signup_deadline
            and get_user_role(request.user, org=org) != "LeadMentor"
        ):
            messages.error(request, "The signup deadline has passed.")
            return redirect("travel:event_list", program_id=self.program.id)

        departure = _resolve_departure_for_event(event, request.POST)
        signup, created = TravelParentChaperoneSignup.objects.for_organization(
            org
        ).get_or_create(
            organization=org,
            adult=adult,
            event=event,
            defaults={"departure": departure},
        )
        if (
            event.has_organized_travel
            and not created
            and signup.departure_id != (departure.id if departure else None)
        ):
            signup.departure = departure
            signup.save(update_fields=["departure"])

        if created:
            messages.success(
                request,
                f"{adult.display_name} is signed up to chaperone {event.name}.",
            )
            _notify_with_warning(
                request, notify_parent_chaperone_signup_created, signup
            )
        else:
            messages.info(
                request,
                f"{adult.display_name} is already signed up to chaperone {event.name}.",
            )
        return redirect("travel:event_list", program_id=self.program.id)

    def _resolve_adult(self, request, event):
        """Return the Adult being signed up, or None (an error message was
        added). Lead Mentors pick any eligible parent; other users sign up as
        themselves and must be eligible."""
        role = get_user_role(request.user, org=getattr(request, "organization", None))
        if role == "LeadMentor":
            adult = (
                TravelParentChaperoneSignup.eligible_adults(self.program)
                .filter(pk=request.POST.get("adult"))
                .first()
            )
            if adult is None:
                messages.error(request, "That parent isn't eligible to chaperone.")
            return adult
        try:
            adult = request.user.adult_profile
        except Exception:
            adult = None
        if (
            adult is None
            or adult.organization_id != self.program.organization_id
            or not TravelParentChaperoneSignup.eligible_adults(self.program)
            .filter(pk=adult.pk)
            .exists()
        ):
            messages.error(
                request,
                "Only parents of a student in this program can sign up to chaperone.",
            )
            return None
        return adult


class TravelParentChaperoneCancelView(LoginRequiredMixin, TravelProgramMixin, View):
    """A parent backs out of their own chaperone sign-up."""

    def post(self, request, program_id, pk):
        org = getattr(request, "organization", None)
        event = get_object_or_404(
            TravelEvent.objects.for_organization(org), pk=pk, program=self.program
        )
        try:
            adult = request.user.adult_profile
            signup = TravelParentChaperoneSignup.objects.for_organization(org).get(
                adult=adult, adult__organization=org, event=event
            )
        except Exception:
            messages.error(request, "You are not signed up to chaperone this trip.")
            return redirect("travel:event_list", program_id=self.program.id)
        log_deletion(
            resource=signup,
            request=request,
            before={"adult": str(signup.adult), "event": event.name},
            notes=f"Parent cancelled chaperone signup for '{event.name}'.",
        )
        signup.delete()
        _notify_with_warning(request, notify_parent_chaperone_signup_cancelled, signup)
        messages.info(
            request, f"{adult.display_name} is no longer chaperoning {event.name}."
        )
        return redirect("travel:event_list", program_id=self.program.id)


class TravelParentChaperoneRemoveView(
    LoginRequiredMixin, TravelProgramMixin, LeadMentorRequiredMixin, View
):
    """Lead Mentors remove a parent from a trip's chaperone list."""

    def post(self, request, program_id, pk):
        org = getattr(request, "organization", None)
        signup = get_object_or_404(
            TravelParentChaperoneSignup.objects.for_organization(org),
            pk=pk,
            event__program=self.program,
            adult__organization=org,
            event__organization=org,
        )
        name, event_name = signup.adult.display_name, signup.event.name
        log_deletion(
            resource=signup,
            request=request,
            before={"adult": str(signup.adult), "event": event_name},
            notes=f"Lead Mentor removed {name} from chaperoning '{event_name}'.",
        )
        signup.delete()
        _notify_with_warning(request, notify_parent_chaperone_signup_cancelled, signup)
        messages.info(request, f"{name} is no longer chaperoning {event_name}.")
        return redirect("travel:event_list", program_id=self.program.id)


def _travel_event_for_arrangements(request, program, pk, *, for_update=False):
    organization = getattr(request, "organization", None)
    events = TravelEvent.objects.for_organization(organization)
    if for_update:
        events = events.select_for_update()
    return get_object_or_404(
        events,
        pk=pk,
        organization=organization,
        program=program,
        program__organization=organization,
    )


def _room_assignments_context(request, event, form, students, adults):
    travelers = students + adults
    for traveler in travelers:
        traveler["room_input"] = form[traveler["room_field"]]
    travelers.sort(
        key=lambda traveler: (
            traveler["room_number"] is None,
            traveler["room_number"] or 0,
            traveler["name"].casefold(),
        )
    )
    room_groups = [
        {
            "room_number": room_number,
            "hotel_room_label": (event.hotel_room_labels or {}).get(
                str(room_number), ""
            ),
            "hotel_room_input": form[f"hotel_room_label_{room_number}"],
            "travelers": [
                traveler
                for traveler in travelers
                if traveler["room_number"] == room_number
            ],
        }
        for room_number in range(1, event.hotel_room_count + 1)
    ]
    return render(
        request,
        "travel/room_assignments.html",
        {
            "program": event.program,
            "event": event,
            "travelers": travelers,
            "room_groups": room_groups,
            "unassigned_travelers": [
                traveler for traveler in travelers if traveler["room_number"] is None
            ],
            "room_assignments_form": form,
            "can_edit": user_is_lead_mentor(
                request.user, org=getattr(request, "organization", None)
            ),
        },
    )


class TravelRoomAssignmentsView(
    LoginRequiredMixin,
    TravelProgramMixin,
    MentorTripDetailsReadPermissionMixin,
    View,
):
    """Show a trip's room chart to its travelers; only leads may edit it."""

    def get(self, request, program_id, pk):
        event = _travel_event_for_arrangements(request, self.program, pk)
        if not event.needs_hotel or not _user_can_view_travel_event(request, event):
            raise Http404

        students, adults = _event_travelers(
            event, getattr(request, "organization", None)
        )
        form = TravelRoomAssignmentsForm(event=event, travelers=students + adults)
        return _room_assignments_context(request, event, form, students, adults)

    def post(self, request, program_id, pk):
        organization = getattr(request, "organization", None)
        if not user_is_lead_mentor(request.user, org=organization):
            raise PermissionDenied

        with transaction.atomic():
            event = _travel_event_for_arrangements(
                request, self.program, pk, for_update=True
            )
            if not event.needs_hotel:
                raise Http404
            students, adults = _event_travelers(event, organization, for_update=True)
            travelers = students + adults
            form = TravelRoomAssignmentsForm(
                request.POST, event=event, travelers=travelers
            )
            if not form.is_valid():
                return _room_assignments_context(request, event, form, students, adults)

            before = {
                "hotel_room_count": event.hotel_room_count,
                "hotel_room_labels": event.hotel_room_labels or {},
                "room_assignments": {
                    str(traveler["room_field"]): traveler["room_number"]
                    for traveler in travelers
                },
            }
            room_count = form.cleaned_data["room_count"]
            room_assignments = {
                str(traveler["room_field"]): form.cleaned_data[
                    str(traveler["room_field"])
                ]
                for traveler in travelers
            }
            hotel_room_labels = dict(event.hotel_room_labels or {})
            for room_number in range(1, room_count + 1):
                field_name = f"hotel_room_label_{room_number}"
                if field_name not in form.data:
                    continue
                label = form.cleaned_data[field_name]
                if label:
                    hotel_room_labels[str(room_number)] = label
                else:
                    hotel_room_labels.pop(str(room_number), None)
            after = {
                "hotel_room_count": room_count,
                "hotel_room_labels": hotel_room_labels,
                "room_assignments": room_assignments,
            }

            if before != after:
                event.hotel_room_count = room_count
                event.hotel_room_labels = hotel_room_labels
                event.save(
                    update_fields=[
                        "hotel_room_count",
                        "hotel_room_labels",
                        "updated_at",
                    ]
                )
                for traveler in travelers:
                    room_number = form.cleaned_data[traveler["room_field"]]
                    for assignment in traveler["assignments"]:
                        if assignment.room_number != room_number:
                            assignment.room_number = room_number
                            assignment.save(update_fields=["room_number"])
                log_event(
                    event=AuditEvent.TRAVEL_ROOM_ASSIGNMENTS_UPDATED,
                    resource=event,
                    request=request,
                    organization=organization,
                    before=before,
                    after=after,
                    notes="Lead Mentor updated trip room assignments.",
                )

        messages.success(request, "Room assignments saved.")
        return redirect(
            "travel:room_assignments", program_id=self.program.pk, pk=event.pk
        )


class TravelEmergencyContactsView(
    LoginRequiredMixin,
    TravelProgramMixin,
    MentorTripDetailsReadPermissionMixin,
    View,
):
    """Show emergency phone contacts to current travelers and trip leads."""

    def get(self, request, program_id, pk):
        event = _travel_event_for_arrangements(request, self.program, pk)
        if not _user_can_view_travel_event(request, event):
            raise Http404

        organization = getattr(request, "organization", None)
        viewer_is_student = get_user_role(request.user, org=organization) == "Student"
        students, adults = _event_travelers(
            event, organization, include_students=not viewer_is_student
        )
        if viewer_is_student:
            adults = [
                traveler
                for traveler in adults
                if "Mentor" in traveler["roles"] or "Lead Mentor" in traveler["roles"]
            ]
        else:
            _attach_event_guardians(students, organization)
        return render(
            request,
            "travel/emergency_contacts.html",
            {
                "program": event.program,
                "event": event,
                "students": students,
                "adult_travelers": adults,
                "viewer_is_student": viewer_is_student,
            },
        )
