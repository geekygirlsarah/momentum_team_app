import datetime
from decimal import Decimal
from operator import itemgetter

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.mail import EmailMultiAlternatives
from django.db import IntegrityError, transaction
from django.db.models import Count, Prefetch, Q, Value
from django.db.models.functions import Coalesce, Lower, NullIf
from django.http import FileResponse, Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.generic import CreateView, DetailView, ListView, UpdateView, View

from applications.models import ProgramApplicationQuestion

from ..forms import (
    AddExistingStudentToProgramForm,
    ProgramApplicationQuestionForm,
    ProgramDocumentForm,
    ProgramEmailForm,
    ProgramForm,
    QuickCreateStudentForm,
)
from ..models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Group,
    Program,
    ProgramDocument,
    Student,
    StudentDocument,
    Team,
)
from ..permission_views import (
    MentorOrLeadMentorRequiredMixin,
    TeamAssignmentPermissionMixin,
    can_user_mail_merge,
    can_user_read,
    can_user_write,
    get_user_role,
)
from ..utils import (
    active_students_in_program,
    get_safe_url,
    get_student_balance_data,
    resolve_address_points,
)
from ..utils.email_async import send_messages_in_background
from ..utils.email_html import build_email_parts
from ..utils.notifications import SenderUnavailableError, get_sender_connection
from .mixins import (
    DynamicReadPermissionMixin,
    LogFormSaveMixin,
    StudentQuerysetRoleMixin,
    TenantLeadMentorPermissionRequiredMixin,
    logger,
)

try:
    from attendance.models import DigitalSignout, DigitalSignoutConfig, StudentPresence
    from attendance.signout_utils import _clear_unlocked, _is_unlocked, _set_unlocked
    from attendance.signout_views import _active_students
except ImportError:
    DigitalSignout = None
    DigitalSignoutConfig = None
    StudentPresence = None
    _set_unlocked = _clear_unlocked = _is_unlocked = None
    _active_students = None


def _log_enrollment_group_change(
    request, enrollment, before_group_ids, after_group_ids
):
    before_ids = sorted(before_group_ids)
    after_ids = sorted(after_group_ids)
    if before_ids == after_ids:
        return

    from audit.events import AuditEvent
    from audit.service import log_event

    log_event(
        request=request,
        event=AuditEvent.ENROLLMENT_CHANGED,
        resource=enrollment,
        before={"group_ids": before_ids},
        after={"group_ids": after_ids},
        notes=f"Program group assignments changed for enrollment {enrollment.pk}.",
    )


class ProgramListView(LoginRequiredMixin, DynamicReadPermissionMixin, ListView):
    model = Program
    template_name = "home.html"  # landing page
    context_object_name = "programs"
    section = "programs"

    def get_queryset(self):
        # Base queryset with prefetched features and student counts
        qs = (
            Program.objects.for_organization(
                getattr(self.request, "organization", None)
            )
            .prefetch_related("features")
            .annotate(
                active_student_count=Count(
                    "enrollment",
                    filter=Q(
                        enrollment__active=True,
                        enrollment__student__graduated=False,
                    ),
                    distinct=True,
                ),
                total_student_count=Count("enrollment", distinct=True),
            )
        )

        role = get_user_role(self.request.user, org=self.request.organization)
        if role == "Mentor":
            # Mentors see all active programs. Current and upcoming ones are
            # fully accessible; past ones are listed read-only (their detail
            # pages stay blocked via can_user_read).
            qs = qs.filter(active=True)
        elif role in ("Student", "Parent", "Alumni"):
            # Students and Parents should not see the program list
            return Program.objects.none()
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        context["role"] = get_user_role(
            self.request.user, org=self.request.organization
        )
        today = timezone.localdate()
        programs = list(context["programs"])

        def program_lifecycle_status(program):
            if not program.active:
                return "past"
            start_date = program.start_date
            end_date = program.end_date
            if start_date and start_date > today:
                return "future"
            if end_date and end_date < today:
                return "past"
            # If only start or only end or none: treat as current if not clearly future/past
            return "current"

        future = sorted(
            [p for p in programs if program_lifecycle_status(p) == "future"],
            key=lambda p: (
                p.start_date or datetime.date.max,
                (p.name or "").lower(),
            ),
        )

        current = sorted(
            [p for p in programs if program_lifecycle_status(p) == "current"],
            key=lambda p: (p.name or "").lower(),
        )

        past = sorted(
            [p for p in programs if program_lifecycle_status(p) == "past"],
            key=lambda p: (
                -(p.end_date or p.start_date or datetime.date.min).toordinal(),
                (p.name or "").lower(),
            ),
        )

        # Group past programs by school year (July–June) based on end date,
        # newest school year first.
        def school_year_label(program):
            end_date = program.end_date
            if end_date:
                start = end_date.year if end_date.month >= 7 else end_date.year - 1
                return f"{start}-{start + 1}"
            start_date = program.start_date
            if start_date:
                return str(start_date.year)
            return "Unknown"

        past_grouped = {}
        for p in past:
            past_grouped.setdefault(school_year_label(p), []).append(p)
        for label in past_grouped:
            past_grouped[label].sort(
                key=lambda p: (
                    -(p.end_date or p.start_date or datetime.date.min).toordinal(),
                    (p.name or "").lower(),
                )
            )
        past_programs_by_year = sorted(
            past_grouped.items(), key=itemgetter(0), reverse=True
        )

        active_count = len(current)
        upcoming_count = len(future)
        past_count = len(past)
        total_enrolled_active = sum(
            getattr(p, "active_student_count", 0) for p in current
        )

        context.update(
            {
                "future_programs": future,
                "current_programs": current,
                "past_programs": past,
                "past_programs_by_year": past_programs_by_year,
                "active_programs_count": active_count,
                "upcoming_programs_count": upcoming_count,
                "past_programs_count": past_count,
                "past_seasons_count": len(past_programs_by_year),
                "total_enrolled_active_students": total_enrolled_active,
            }
        )
        return context


class ProgramStudentPhotoListView(
    LoginRequiredMixin, StudentQuerysetRoleMixin, ListView
):
    model = Enrollment
    template_name = "students/photo_grid.html"
    context_object_name = "enrollments"
    paginate_by = 48

    def dispatch(self, request, *args, **kwargs):
        org = getattr(request, "organization", None)
        if org is None:
            raise Http404
        self.program = get_object_or_404(
            Program.objects.for_organization(org), pk=kwargs.get("pk")
        )
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        org = getattr(self.request, "organization", None)
        qs = (
            Enrollment.objects.for_organization(org)
            .filter(program=self.program, student__organization=org)
            .select_related("student", "team")
            .prefetch_related(
                Prefetch(
                    "groups",
                    queryset=Group.objects.for_organization(org).filter(
                        program=self.program
                    ),
                )
            )
        )

        role = get_user_role(self.request.user, org=self.request.organization)
        if role == "Student":
            try:
                student = self.request.user.student_profile
                # Students may view the photo grid for programs they are enrolled in,
                # seeing all active peers (like ProgramDetailView). Hide other programs.
                if (
                    not Enrollment.objects.for_organization(org)
                    .filter(
                        program=self.program, student=student, student__organization=org
                    )
                    .exists()
                ):
                    return Enrollment.objects.none()
            except (Student.DoesNotExist, AttributeError):
                return Enrollment.objects.none()
        else:
            qs = self.filter_students_by_role(
                qs,
                adults_field="student__adults",
                student_field="student",
                empty_queryset=Enrollment.objects.none(),
            )

        return qs.annotate(
            sort_first=Lower(
                Coalesce(
                    NullIf("student__preferred_first_name", Value("")),
                    "student__legal_first_name",
                )
            ),
            sort_last=Lower("student__last_name"),
        ).order_by("sort_first", "sort_last")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["program"] = self.program
        context["role"] = get_user_role(
            self.request.user, org=self.request.organization
        )
        # Compatibility for the template which expects 'students'
        context["students"] = context["enrollments"]
        # Split the page's enrollments into active and inactive sections so
        # inactive (dropped/graduated) students aren't mixed in with active ones.
        page_enrollments = list(context["enrollments"])
        context["active_enrollments"] = [
            e for e in page_enrollments if e.active and not e.student.graduated
        ]
        context["inactive_enrollments"] = [
            e for e in page_enrollments if not (e.active and not e.student.graduated)
        ]
        if context["role"] == "Student":
            # Students see only active peers
            context["inactive_enrollments"] = []
        return context


class ProgramEmergencyContactsView(
    LoginRequiredMixin, MentorOrLeadMentorRequiredMixin, View
):
    """Lists active students in a program with their contact info, plus the
    email and phone number of every parent/guardian on file for each student.

    Each student is shown with their Primary Guardian, Secondary Guardian,
    and any other parents/guardians on file."""

    template_name = "programs/emergency_contacts.html"

    def _split_guardians(self, student):
        """Return (primary, secondary, others) guardians for a student.

        Falls back to the first/second parents on file when the
        primary_contact/secondary_contact fields aren't set.
        """
        relationships = student.organization_guardian_relationships
        parents = []
        parents_by_relationship = {}
        for relationship in relationships:
            adult = relationship.adult
            adult.attached_rel = relationship.relationship_to_student
            adult.specific_rel = relationship.specific_relationship or ""
            parents.append(adult)
            parents_by_relationship[relationship.pk] = adult

        primary = parents_by_relationship.get(student.primary_contact_relationship_id)
        primary = primary or (parents[0] if parents else None)
        remaining = [p for p in parents if p.pk != getattr(primary, "pk", None)]
        secondary = parents_by_relationship.get(
            student.secondary_contact_relationship_id
        )
        if secondary is None or secondary.pk == getattr(primary, "pk", None):
            secondary = remaining[0] if remaining else None
        others = [p for p in remaining if p.pk != getattr(secondary, "pk", None)]
        return primary, secondary, others

    def get(self, request, program_id):
        org = getattr(request, "organization", None)
        program = get_object_or_404(
            Program.objects.for_organization(org), pk=program_id
        )
        guardian_relationships = AdultStudentRelationship.objects.for_organization(org)
        if org is not None:
            guardian_relationships = guardian_relationships.filter(
                adult__organization=org
            )
        guardian_relationships = guardian_relationships.select_related(
            "adult"
        ).order_by("pk")

        students = active_students_in_program(program, organization=org)
        if org is not None:
            students = students.filter(enrollment__organization=org)
        students = (
            students.select_related("school")
            .prefetch_related(
                Prefetch(
                    "adultstudentrelationship_set",
                    queryset=guardian_relationships,
                    to_attr="organization_guardian_relationships",
                )
            )
            .annotate(
                sort_first=Coalesce(
                    NullIf("preferred_first_name", Value("")), "legal_first_name"
                ),
            )
            .order_by(Lower("sort_first"), Lower("last_name"))
        )
        rows = []
        for student in students:
            primary, secondary, others = self._split_guardians(student)
            rows.append(
                {
                    "student": student,
                    "primary": primary,
                    "primary_rel": getattr(primary, "attached_rel", ""),
                    "secondary": secondary,
                    "secondary_rel": getattr(secondary, "attached_rel", ""),
                    "others": [
                        {"adult": p, "rel": getattr(p, "attached_rel", "")}
                        for p in others
                    ],
                }
            )
        return render(
            request,
            self.template_name,
            {
                "program": program,
                "rows": rows,
            },
        )


class ProgramMedicalInfoView(LoginRequiredMixin, MentorOrLeadMentorRequiredMixin, View):
    """Lists active students in a program who have allergy, dietary, or
    medical information on file."""

    template_name = "programs/medical_info.html"

    def get(self, request, program_id):
        org = getattr(request, "organization", None)
        program = get_object_or_404(
            Program.objects.for_organization(org), pk=program_id
        )
        students = (
            active_students_in_program(program, organization=org)
            .filter(
                Q(allergies__isnull=False)
                | Q(dietary_restrictions__isnull=False)
                | Q(medical_notes__isnull=False)
            )
            .exclude(
                Q(allergies__isnull=True) | Q(allergies=""),
                Q(dietary_restrictions__isnull=True) | Q(dietary_restrictions=""),
                Q(medical_notes__isnull=True) | Q(medical_notes=""),
            )
            .annotate(
                sort_first=Coalesce(
                    NullIf("preferred_first_name", Value("")), "legal_first_name"
                ),
            )
            .order_by(Lower("sort_first"), Lower("last_name"))
        )
        students_list = list(students)
        total_with_info = len(students_list)
        allergies_count = sum(
            1 for s in students_list if bool(s.allergies and s.allergies.strip())
        )
        dietary_count = sum(
            1
            for s in students_list
            if bool(s.dietary_restrictions and s.dietary_restrictions.strip())
        )
        medical_notes_count = sum(
            1
            for s in students_list
            if bool(s.medical_notes and s.medical_notes.strip())
        )

        return render(
            request,
            self.template_name,
            {
                "program": program,
                "students": students_list,
                "total_with_info": total_with_info,
                "allergies_count": allergies_count,
                "dietary_count": dietary_count,
                "medical_notes_count": medical_notes_count,
            },
        )


class ProgramDetailView(LoginRequiredMixin, DynamicReadPermissionMixin, DetailView):
    model = Program
    template_name = "programs/detail.html"
    context_object_name = "program"
    section = "programs"

    def get_queryset(self):
        return Program.objects.for_organization(
            getattr(self.request, "organization", None)
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        program = self.object
        org = getattr(self.request, "organization", None) or program.organization
        context["role"] = get_user_role(self.request.user, org=org)

        role = context["role"]
        if role == "LeadMentor":
            context["student_export_column_sections"] = (
                _student_export_column_sections()
            )

        # Prepare annotated queryset for consistent sorting
        base_qs = (
            Enrollment.objects.for_organization(org)
            .filter(program=program)
            .select_related("student", "student__user", "team")
            .prefetch_related(
                Prefetch(
                    "groups",
                    queryset=Group.objects.for_organization(org).filter(
                        program=program
                    ),
                )
            )
            .annotate(
                sort_first=Lower(
                    Coalesce(
                        NullIf("student__preferred_first_name", Value("")),
                        "student__legal_first_name",
                    )
                ),
                sort_last=Lower("student__last_name"),
            )
        )
        if org is not None:
            base_qs = base_qs.filter(student__organization=org)

        # Parent restriction
        if role == "Parent":
            try:
                adult = self.request.user.adult_profile
                base_qs = base_qs.filter(student__adults=adult)
            except (Adult.DoesNotExist, AttributeError):
                base_qs = Enrollment.objects.none()

        # Split into active and inactive sections
        context["active_enrollments"] = base_qs.filter(
            active=True, student__graduated=False
        ).order_by("sort_first", "sort_last")
        context["inactive_enrollments"] = base_qs.exclude(
            active=True, student__graduated=False
        ).order_by("sort_first", "sort_last")

        active_enrollments_list = list(context["active_enrollments"])
        inactive_enrollments_list = list(context["inactive_enrollments"])
        context["active_enrollments_count"] = len(active_enrollments_list)
        context["inactive_enrollments_count"] = len(inactive_enrollments_list)
        context["active_teams_count"] = len(
            {e.team_id for e in active_enrollments_list if e.team_id}
        )

        # Detailed group breakdowns with student counts
        team_counts = {}
        for e in active_enrollments_list:
            if e.team:
                team_counts[e.team] = team_counts.get(e.team, 0) + 1
        context["team_breakdown"] = [
            {
                "id": t.id,
                "name": str(t),
                "short_name": f"{t.team_type} {t.number}",
                "full_name": f"{t.team_type} {t.number}{(' ' + t.name) if t.name else ''}",
                "color": t.color,
                "count": count,
            }
            for t, count in sorted(
                team_counts.items(), key=lambda x: (x[0].team_type, x[0].number)
            )
        ]

        group_counts = {}
        for enrollment in active_enrollments_list:
            for group in enrollment.groups.all():
                group_counts[group] = group_counts.get(group, 0) + 1
        context["group_breakdown"] = [
            {
                "id": group.id,
                "name": group.name,
                "color": group.color,
                "count": count,
            }
            for group, count in sorted(
                group_counts.items(), key=lambda x: x[0].name.lower()
            )
        ]
        context["active_groups_count"] = len(group_counts)
        context["has_group_breakdowns"] = bool(
            context["team_breakdown"] or context["group_breakdown"]
        )

        if "background-checks" in program.feature_keys:
            from programs.models.adults import get_active_background_check_types

            active_types = [
                t
                for t in get_active_background_check_types(org)
                if t.applies_to_students
            ]
            context["bg_checks_needed_count"] = sum(
                1
                for e in active_enrollments_list
                if e.student.needs_background_check(active_types=active_types)
            )
        else:
            context["bg_checks_needed_count"] = 0

        # Health & Medical Alert Count
        context["can_view_medical"] = can_user_read(
            self.request.user, "health_medical", org=org
        )
        if context["can_view_medical"]:
            context["medical_alerts_count"] = sum(
                1
                for e in active_enrollments_list
                if bool(
                    e.student.allergies
                    or e.student.dietary_restrictions
                    or e.student.medical_notes
                )
            )
        else:
            context["medical_alerts_count"] = 0

        # Pending Order Requests
        if "orders" in program.feature_keys:
            try:
                from orders.models import OrderItem

                pending_items = list(
                    OrderItem.objects.filter(program=program, order__isnull=True)
                )
                context["pending_orders_count"] = len(pending_items)
                context["pending_orders_total"] = sum(
                    (item.total or Decimal("0")) for item in pending_items
                )
            except Exception:
                context["pending_orders_count"] = 0
                context["pending_orders_total"] = Decimal("0")
        else:
            context["pending_orders_count"] = 0
            context["pending_orders_total"] = Decimal("0")

        # Team / Group Assignments
        assigned_count = sum(
            1 for e in active_enrollments_list if e.team_id or e.groups.exists()
        )
        context["assigned_students_count"] = assigned_count
        context["unassigned_students_count"] = (
            context["active_enrollments_count"] - assigned_count
        )
        context["has_teams_or_groups"] = bool(
            context["active_teams_count"] > 0
            or program.groups.exists()
            or Team.objects.for_organization(program.organization).exists()
        )

        # Attendance / Sign-out Status
        if (
            "signout-sheet" in program.feature_keys
            or "attendance" in program.feature_keys
        ):
            try:
                from attendance.models import StudentPresence

                today = timezone.localdate()
                context["today_present_count"] = StudentPresence.objects.filter(
                    program=program, date=today, status=StudentPresence.PRESENT
                ).count()
                context["has_attendance"] = True
            except Exception:
                context["today_present_count"] = 0
                context["has_attendance"] = False
        else:
            context["today_present_count"] = 0
            context["has_attendance"] = False

        # Context-aware metric card selection priority:
        # 1. Pending Orders
        # 2. Teams / Groups
        # 3. Today's Attendance
        # 4. Program Status
        # 5. Fewer cards (None)
        if context["pending_orders_count"] > 0:
            context["dynamic_card"] = "orders"
        elif context["has_teams_or_groups"] and context["active_enrollments_count"] > 0:
            context["dynamic_card"] = "teams"
        elif context["has_attendance"]:
            context["dynamic_card"] = "attendance"
        elif program.active or getattr(program, "status", "") in ("Active", "Upcoming"):
            context["dynamic_card"] = "status"
        else:
            context["dynamic_card"] = None

        # Backwards compatibility (old templates may rely on a single list)
        context["active_students"] = [e.student for e in active_enrollments_list]
        context["inactive_students"] = [e.student for e in inactive_enrollments_list]
        context["enrolled_students"] = (
            context["active_students"] + context["inactive_students"]
        )

        context["teams"] = Team.objects.for_organization(org)
        context["groups"] = Group.objects.for_organization(org).filter(program=program)

        if role in ("Mentor", "Student"):
            context["can_manage_students"] = False
            context["can_add_payment"] = False
            context["can_manage_fees"] = False
            context["can_view_payments"] = False
            context["can_view_attendance"] = False
            context["can_view_documents"] = False
            # Mentors and Students see only active peers, no inactive section
            context["inactive_enrollments"] = Enrollment.objects.none()
            context["inactive_students"] = []
            context["inactive_enrollments_count"] = 0
            context["enrolled_students"] = list(context["active_students"])
        else:
            context["can_manage_students"] = can_user_write(
                self.request.user, "student_info", obj=program, org=org
            )
            context["can_add_payment"] = can_user_write(
                self.request.user, "payments", obj=program, org=org
            )
            context["can_manage_fees"] = can_user_write(
                self.request.user, "fees", obj=program, org=org
            )
            context["can_view_payments"] = can_user_read(
                self.request.user, "payments", obj=program, org=org
            )
            context["can_view_attendance"] = can_user_read(
                self.request.user, "attendance", obj=program, org=org
            )
            context["can_view_documents"] = can_user_read(
                self.request.user, "student_documents", obj=program, org=org
            )

        # Document management: any user who can edit the program can manage
        # the blank documents attached to it (used by the application wizard
        # Step 9 signed-document upload flow).
        context["can_manage_documents"] = can_user_write(
            self.request.user, "programs", obj=program, org=org
        ) or self.request.user.has_perm("programs.change_program")
        context["program_documents"] = program.documents.all().order_by(
            "display_order", "name"
        )

        if context["can_manage_students"]:
            context["add_existing_form"] = AddExistingStudentToProgramForm(
                program=program
            )
            context["quick_create_form"] = QuickCreateStudentForm()

        context["program_has_fees"] = program.fees.exists()
        return context


class ProgramStudentDocumentsView(
    LoginRequiredMixin, DynamicReadPermissionMixin, DetailView
):
    model = Program
    template_name = "programs/student_documents.html"
    context_object_name = "program"
    section = "student_documents"

    def get_queryset(self):
        return Program.objects.for_organization(
            getattr(self.request, "organization", None)
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        program = self.object
        org = getattr(self.request, "organization", None)

        # Get all required documents for this program
        docs = program.documents.all().order_by("display_order", "name")
        context["program_documents"] = docs

        # Get all students enrolled in this program
        enrollments = (
            Enrollment.objects.for_organization(org)
            .filter(
                program=program,
                student__in=Student.objects.for_organization(org),
            )
            .select_related("student")
            .prefetch_related(
                Prefetch(
                    "student__signed_documents",
                    queryset=StudentDocument.objects.filter(
                        program_document__program=program
                    ),
                )
            )
            .annotate(
                sort_first=Lower(
                    Coalesce(
                        NullIf("student__preferred_first_name", Value("")),
                        "student__legal_first_name",
                    )
                ),
                sort_last=Lower("student__last_name"),
            )
            .order_by("sort_last", "sort_first")
        )

        # Build a matrix of student -> {doc_id: signed_doc}
        student_docs = []
        total_students = 0
        complete_students = 0
        required_doc_ids = {d.id for d in docs if d.is_required}

        for e in enrollments:
            student = e.student
            submissions = {
                signed_document.program_document_id: signed_document
                for signed_document in student.signed_documents.all()
            }
            is_active = e.active and not student.graduated
            if is_active:
                total_students += 1
                if required_doc_ids and required_doc_ids.issubset(submissions.keys()):
                    complete_students += 1
                elif not required_doc_ids:
                    complete_students += 1
            student_docs.append(
                {
                    "student": student,
                    "submissions": submissions,
                    "active": is_active,
                }
            )

        context["student_docs"] = student_docs
        context["total_students"] = total_students
        context["complete_students"] = complete_students
        context["required_docs_count"] = len(required_doc_ids)
        context["role"] = get_user_role(
            self.request.user, org=self.request.organization
        )
        return context


class ProgramCreateView(
    LoginRequiredMixin,
    TenantLeadMentorPermissionRequiredMixin,
    LogFormSaveMixin,
    CreateView,
):
    model = Program
    form_class = ProgramForm
    template_name = "programs/form.html"
    permission_required = "programs.add_program"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = getattr(self.request, "organization", None)
        return kwargs

    def form_valid(self, form):
        form.instance.organization = getattr(self.request, "organization", None)
        return super().form_valid(form)

    def get_success_url(self):
        return reverse("program_detail", args=[self.object.pk])


class ProgramUpdateView(
    LoginRequiredMixin,
    TenantLeadMentorPermissionRequiredMixin,
    LogFormSaveMixin,
    UpdateView,
):
    model = Program
    form_class = ProgramForm
    template_name = "programs/form.html"
    permission_required = "programs.change_program"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = getattr(self.request, "organization", None)
        return kwargs

    def get_queryset(self):
        return Program.objects.for_organization(
            getattr(self.request, "organization", None)
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        program = self.object
        org = getattr(self.request, "organization", None)
        context["can_manage_documents"] = can_user_write(
            self.request.user, "programs", obj=program, org=org
        ) or self.request.user.has_perm("programs.change_program")
        context["program_documents"] = program.documents.all().order_by(
            "display_order", "name"
        )
        context["application_questions"] = (
            ProgramApplicationQuestion.objects.for_organization(org).filter(
                program=program, program__organization=org
            )
        )
        return context

    def get_success_url(self):
        return reverse("program_detail", args=[self.object.pk])


class ProgramStudentAddView(
    LoginRequiredMixin, TenantLeadMentorPermissionRequiredMixin, View
):
    permission_required = "programs.change_student"

    def post(self, request, pk):
        organization = getattr(request, "organization", None)
        program = get_object_or_404(
            Program.objects.for_organization(organization), pk=pk
        )
        form = AddExistingStudentToProgramForm(request.POST, program=program)
        if form.is_valid():
            student = form.cleaned_data["student"]
            Enrollment.objects.get_or_create(
                organization=organization,
                student=student,
                program=program,
            )
            messages.success(request, f"Added {student} to {program}.")
        else:
            messages.error(request, "Could not add student to program.")
        return redirect("program_detail", pk=program.pk)


class ProgramStudentQuickCreateView(
    LoginRequiredMixin, TenantLeadMentorPermissionRequiredMixin, View
):
    permission_required = "programs.add_student"

    def post(self, request, pk):
        organization = getattr(request, "organization", None)
        program = get_object_or_404(
            Program.objects.for_organization(organization), pk=pk
        )
        form = QuickCreateStudentForm(request.POST)
        if form.is_valid():
            student = form.save(commit=False)
            student.organization = organization
            student.save()
            Enrollment.objects.get_or_create(
                organization=organization,
                student=student,
                program=program,
            )
            messages.success(request, f"Created {student} and added to {program}.")
        else:
            messages.error(request, "Could not create student.")
        return redirect("program_detail", pk=program.pk)


class ProgramEnrollmentUpdateView(
    LoginRequiredMixin, TeamAssignmentPermissionMixin, View
):
    def post(self, request, pk):
        enrollment_id = request.POST.get("enrollment_id")
        team_id = request.POST.get("team_id")
        group_ids_present = "group_ids" in request.POST
        group_ids = request.POST.getlist("group_ids")
        active = request.POST.get("active")
        enrollment = get_object_or_404(
            Enrollment.objects.for_organization(request.organization),
            id=enrollment_id,
            program_id=pk,
            student__organization=request.organization,
        )

        updated_fields = []
        # Only LeadMentors may toggle active status; mentors are limited to assignments.
        role = get_user_role(request.user, org=request.organization)
        if active is not None:
            if role != "LeadMentor":
                # Silently ignore active toggle for non-lead mentors
                pass
            else:
                new_active = active.lower() == "true"
                if enrollment.active != new_active:
                    enrollment.active = new_active
                    updated_fields.append("Active status")

        if team_id is not None:
            if team_id:
                team = get_object_or_404(
                    Team.objects.for_organization(request.organization), id=team_id
                )
                enrollment.team = team
            else:
                enrollment.team = None
            updated_fields.append("Team")

        selected_groups = None
        current_group_ids = None
        if group_ids_present:
            selected_groups = list(
                Group.objects.for_organization(request.organization).filter(
                    id__in=group_ids,
                    program_id=pk,
                )
            )
            if len(selected_groups) != len(set(group_ids)):
                messages.error(
                    request, "One or more selected groups are not in this program."
                )
                return redirect("program_detail", pk=pk)
            current_group_ids = set(enrollment.groups.values_list("id", flat=True))
            selected_group_ids = {group.id for group in selected_groups}
            if current_group_ids != selected_group_ids:
                updated_fields.append("Groups")

        enrollment.save()
        if selected_groups is not None and "Groups" in updated_fields:
            enrollment.groups.set(selected_groups)
            _log_enrollment_group_change(
                request,
                enrollment,
                current_group_ids,
                selected_group_ids,
            )
        if updated_fields:
            messages.success(
                request,
                f"{' and '.join(updated_fields)} updated for {enrollment.student}.",
            )
        next_url = request.POST.get("next")
        safe_url = get_safe_url(request, next_url)
        if safe_url:
            return redirect(safe_url)
        return redirect("program_detail", pk=pk)


class ProgramStudentDeactivateView(
    LoginRequiredMixin, TenantLeadMentorPermissionRequiredMixin, View
):
    permission_required = "programs.change_student"

    def post(self, request, pk, student_id):
        from audit.events import AuditEvent
        from audit.service import log_event

        organization = getattr(request, "organization", None)
        program = get_object_or_404(
            Program.objects.for_organization(organization), pk=pk
        )
        student = get_object_or_404(
            Student.objects.for_organization(organization), pk=student_id
        )
        enrollment = (
            Enrollment.objects.for_organization(organization)
            .filter(
                student=student,
                program=program,
                student__organization=organization,
                program__organization=organization,
            )
            .first()
        )
        if enrollment and enrollment.active:
            enrollment.active = False
            enrollment.save(update_fields=["active"])
            log_event(
                request=request,
                event=AuditEvent.ENROLLMENT_CHANGED,
                resource=enrollment,
                before={"active": True},
                after={"active": False},
                notes=(
                    f"{student} marked inactive in {program} "
                    f"(enrollment pk={enrollment.pk})."
                ),
            )
            messages.success(request, f"Marked {student} inactive in {program}.")
        else:
            messages.info(request, f"{student} is already inactive in {program}.")
        return redirect("program_detail", pk=program.pk)


class ProgramStudentActivateView(
    LoginRequiredMixin, TenantLeadMentorPermissionRequiredMixin, View
):
    permission_required = "programs.change_student"

    def post(self, request, pk, student_id):
        from audit.events import AuditEvent
        from audit.service import log_event

        organization = getattr(request, "organization", None)
        program = get_object_or_404(
            Program.objects.for_organization(organization), pk=pk
        )
        student = get_object_or_404(
            Student.objects.for_organization(organization), pk=student_id
        )
        enrollment = (
            Enrollment.objects.for_organization(organization)
            .filter(
                student=student,
                program=program,
                student__organization=organization,
                program__organization=organization,
            )
            .first()
        )
        if enrollment and not enrollment.active:
            enrollment.active = True
            enrollment.save(update_fields=["active"])
            log_event(
                request=request,
                event=AuditEvent.ENROLLMENT_CHANGED,
                resource=enrollment,
                before={"active": False},
                after={"active": True},
                notes=(
                    f"{student} marked active in {program} "
                    f"(enrollment pk={enrollment.pk})."
                ),
            )
            messages.success(request, f"Marked {student} active in {program}.")
        else:
            messages.info(request, f"{student} is already active in {program}.")
        return redirect("program_detail", pk=program.pk)


class ProgramAssignmentView(LoginRequiredMixin, TeamAssignmentPermissionMixin, View):
    template_name = "programs/assignment.html"

    def get(self, request, pk):
        program = get_object_or_404(
            Program.objects.for_organization(request.organization), pk=pk
        )
        enrollments = (
            Enrollment.objects.for_organization(request.organization)
            .filter(program=program, student__organization=request.organization)
            .select_related("student", "team")
            .prefetch_related(
                Prefetch(
                    "groups",
                    queryset=Group.objects.for_organization(
                        request.organization
                    ).filter(program=program),
                )
            )
            .annotate(
                sort_first=Lower(
                    Coalesce(
                        NullIf("student__preferred_first_name", Value("")),
                        "student__legal_first_name",
                    )
                ),
                sort_last=Lower("student__last_name"),
            )
        )
        teams = Team.objects.for_organization(request.organization).order_by("number")
        groups = (
            Group.objects.for_organization(request.organization)
            .filter(program=program)
            .order_by("name")
        )

        # Separate inactive students (inactive enrollment or graduated) so they
        # don't get mixed in with the active ones being assigned.
        active_enrollments = enrollments.filter(
            active=True, student__graduated=False
        ).order_by("sort_first", "sort_last")
        inactive_enrollments = enrollments.exclude(
            active=True, student__graduated=False
        ).order_by("sort_first", "sort_last")

        active_enrollments_list = list(active_enrollments)
        active_students_count = len(active_enrollments_list)
        assigned_team_count = sum(1 for e in active_enrollments_list if e.team_id)
        unassigned_team_count = active_students_count - assigned_team_count
        assigned_group_count = sum(
            1 for e in active_enrollments_list if e.groups.exists()
        )
        unassigned_group_count = active_students_count - assigned_group_count

        return render(
            request,
            self.template_name,
            {
                "program": program,
                "enrollments": enrollments.order_by("sort_first", "sort_last"),
                "active_enrollments": active_enrollments,
                "inactive_enrollments": inactive_enrollments,
                "teams": teams,
                "groups": groups,
                "active_students_count": active_students_count,
                "assigned_team_count": assigned_team_count,
                "unassigned_team_count": unassigned_team_count,
                "assigned_group_count": assigned_group_count,
                "unassigned_group_count": unassigned_group_count,
            },
        )

    def post(self, request, pk):
        program = get_object_or_404(
            Program.objects.for_organization(request.organization), pk=pk
        )

        # Single-student "Clear All Tags" button
        clear_enrollment_id = request.POST.get("clear_enrollment_id")
        if clear_enrollment_id:
            enrollment = get_object_or_404(
                Enrollment.objects.for_organization(request.organization),
                pk=clear_enrollment_id,
                program=program,
                student__organization=request.organization,
            )
            cleared = []
            if enrollment.team_id:
                cleared.append("team")
            group_ids = list(enrollment.groups.values_list("id", flat=True))
            if group_ids:
                cleared.append("groups")
            enrollment.team = None
            enrollment.save()
            enrollment.groups.clear()
            name = enrollment.student.display_name
            messages.success(
                request,
                (
                    f"Cleared {', '.join(cleared) or 'tags'} from {name} {enrollment.student.last_name}."
                    if cleared
                    else f"{name} {enrollment.student.last_name} had no tags to clear."
                ),
            )
            return redirect("program_assignment", pk=pk)

        assignment_type = request.POST.get("assignment_type")
        target_id = request.POST.get("target_id")
        target_ids = request.POST.getlist("target_id")
        student_ids = request.POST.getlist("student_ids")

        if not student_ids:
            messages.warning(request, "No students selected.")
            return redirect("program_assignment", pk=pk)

        enrollments = Enrollment.objects.for_organization(request.organization).filter(
            program=program,
            student__organization=request.organization,
            student_id__in=student_ids,
        )
        enrollment_count = enrollments.count()

        if not target_id:
            if assignment_type == "team":
                enrollments.update(team=None)
                messages.success(
                    request,
                    f"Unassigned team from {len(student_ids)} student(s).",
                )
            elif assignment_type == "group":
                selected_enrollments = list(
                    enrollments.select_related("student", "program")
                )
                enrollment_ids = [enrollment.pk for enrollment in selected_enrollments]
                group_assignments = Enrollment.groups.through.objects.filter(
                    enrollment_id__in=enrollment_ids
                ).values_list("enrollment_id", "group_id")
                group_ids_by_enrollment = {}
                for enrollment_id, group_id in group_assignments:
                    group_ids_by_enrollment.setdefault(enrollment_id, set()).add(
                        group_id
                    )
                Enrollment.groups.through.objects.filter(
                    enrollment_id__in=enrollment_ids
                ).delete()
                for enrollment in selected_enrollments:
                    _log_enrollment_group_change(
                        request,
                        enrollment,
                        group_ids_by_enrollment.get(enrollment.pk, set()),
                        set(),
                    )
                messages.success(
                    request,
                    f"Removed all groups from {enrollment_count} student(s).",
                )
        elif assignment_type == "team":
            team = get_object_or_404(
                Team.objects.for_organization(request.organization), id=target_id
            )
            enrollments.update(team=team)
            messages.success(
                request, f"Assigned {len(student_ids)} students to team {team}."
            )
        elif assignment_type == "group":
            groups = list(
                Group.objects.for_organization(request.organization).filter(
                    program=program, id__in=target_ids
                )
            )
            if len(groups) != len(set(target_ids)):
                messages.error(
                    request, "One or more selected groups are not in this program."
                )
                return redirect("program_assignment", pk=pk)
            selected_enrollments = list(
                enrollments.select_related("student", "program")
            )
            enrollment_ids = [enrollment.pk for enrollment in selected_enrollments]
            group_assignments = Enrollment.groups.through.objects.filter(
                enrollment_id__in=enrollment_ids
            ).values_list("enrollment_id", "group_id")
            group_ids_by_enrollment = {}
            for enrollment_id, group_id in group_assignments:
                group_ids_by_enrollment.setdefault(enrollment_id, set()).add(group_id)
            Enrollment.groups.through.objects.bulk_create(
                [
                    Enrollment.groups.through(
                        enrollment_id=enrollment_id,
                        group_id=group.pk,
                    )
                    for enrollment_id in enrollment_ids
                    for group in groups
                ],
                ignore_conflicts=True,
            )
            added_group_ids = {group.pk for group in groups}
            for enrollment in selected_enrollments:
                _log_enrollment_group_change(
                    request,
                    enrollment,
                    group_ids_by_enrollment.get(enrollment.pk, set()),
                    group_ids_by_enrollment.get(enrollment.pk, set()) | added_group_ids,
                )
            group_names = ", ".join(group.name for group in groups)
            messages.success(
                request,
                f"Added {group_names} to {enrollment_count} student(s).",
            )

        return redirect("program_assignment", pk=pk)


class ProgramEmailView(LoginRequiredMixin, View):
    """Send a bulk email to a program's contacts.

    Lead Mentors can email any program; Mentors can email programs they can
    read (current and upcoming). Accessible via global /programs/messaging/
    or program-scoped /programs/<pk>/email/.
    """

    template_name = "programs/email_form.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            organization = getattr(request, "organization", None)
            if organization is None:
                raise Http404

            role = get_user_role(request.user, org=organization)
            pk = (
                kwargs.get("pk")
                or request.GET.get("program")
                or request.GET.get("program_id")
            )
            if pk:
                try:
                    program = Program.objects.for_organization(organization).get(pk=pk)
                except (Program.DoesNotExist, ValueError):
                    raise Http404
                allowed = (role == "LeadMentor") or (
                    role == "Mentor"
                    and can_user_read(
                        request.user, "programs", program, org=organization
                    )
                )
            else:
                if role == "LeadMentor":
                    allowed = True
                elif role == "Mentor":
                    allowed = any(
                        can_user_read(request.user, "programs", p, org=organization)
                        for p in Program.objects.for_organization(organization).filter(
                            active=True
                        )
                    )
                else:
                    allowed = False
            if not allowed:
                messages.error(
                    request, "You do not have permission to access that section."
                )
                return redirect("home")
        return super().dispatch(request, *args, **kwargs)

    def _get_accessible_programs(self, user, organization):
        if organization is None:
            return Program.objects.none()

        programs = Program.objects.for_organization(organization)
        role = get_user_role(user, org=organization)
        if role == "LeadMentor":
            return programs.order_by("-active", "name")
        elif role == "Mentor":
            return [
                p
                for p in programs.filter(active=True).order_by("name")
                if can_user_read(user, "programs", p, org=organization)
            ]
        return []

    def get(self, request, pk=None):
        organization = getattr(request, "organization", None)
        if organization is None:
            raise Http404

        role = get_user_role(request.user, org=organization)
        accessible_programs = self._get_accessible_programs(request.user, organization)

        program_id = pk or request.GET.get("program") or request.GET.get("program_id")
        program = None
        if program_id:
            try:
                program = Program.objects.for_organization(organization).get(
                    pk=program_id
                )
                if role == "Mentor" and not can_user_read(
                    request.user, "programs", program, org=organization
                ):
                    messages.error(
                        request, "You do not have permission to view that program."
                    )
                    return redirect("home")
            except (Program.DoesNotExist, ValueError):
                raise Http404

        if not program and accessible_programs:
            program = (
                accessible_programs[0]
                if isinstance(accessible_programs, list)
                else accessible_programs.first()
            )

        form = ProgramEmailForm(
            user=request.user,
            program=program,
            organization=organization,
            initial={"program": program} if program else None,
        )
        return self._render(form, program, pk=pk)

    def post(self, request, pk=None):
        organization = getattr(request, "organization", None)
        if organization is None:
            raise Http404

        role = get_user_role(request.user, org=organization)
        program_from_url = (
            get_object_or_404(Program.objects.for_organization(organization), pk=pk)
            if pk
            else None
        )
        form = ProgramEmailForm(
            request.POST,
            user=request.user,
            program=program_from_url,
            organization=organization,
        )
        if form.is_valid():
            program = form.cleaned_data.get("program")
            test_email = form.cleaned_data.get("test_email")
            if (
                program
                and role == "Mentor"
                and not can_user_read(
                    request.user, "programs", program, org=organization
                )
            ):
                messages.error(
                    request, "You do not have permission to email that program."
                )
                return redirect("home")

            groups = form.cleaned_data.get("recipient_groups") or []
            teams = form.cleaned_data.get("teams")
            selected_groups = form.cleaned_data.get("groups")
            subject = form.cleaned_data["subject"]
            html_body = form.cleaned_data["body"]
            # Sanitize + normalize the fragment, wrap it in an email document
            # and inline CSS, so the message renders the way it looked in the
            # compose editor. Also builds a readable plain-text alternative and
            # extracts inline CID image attachments.
            inlined_html_body, text_body, inline_images = build_email_parts(
                html_body,
                organization=program.organization if program else organization,
                subject=subject,
            )

            if program:
                enrollments = Enrollment.objects.filter(
                    organization=organization,
                    program=program,
                    program__organization=organization,
                    student__organization=organization,
                    active=True,
                    student__graduated=False,
                )
                if teams:
                    enrollments = enrollments.filter(team__in=teams)
                if selected_groups:
                    enrollments = enrollments.filter(
                        groups__in=selected_groups,
                        groups__organization=organization,
                        groups__program=program,
                    )

                filtered_student_ids = enrollments.values_list(
                    "student_id", flat=True
                ).distinct()
            else:
                filtered_student_ids = []

            recipients = set()
            if "students" in groups:
                for s in (
                    Student.objects.for_organization(organization)
                    .filter(id__in=filtered_student_ids)
                    .distinct()
                ):
                    if s.personal_email:
                        recipients.add(s.personal_email)
                    elif s.org_email:
                        recipients.add(s.org_email)
            if "parents" in groups:
                parent_ids = (
                    AdultStudentRelationship.objects.for_organization(organization)
                    .filter(
                        student_id__in=filtered_student_ids,
                        student__organization=organization,
                        adult__organization=organization,
                    )
                    .values_list("adult_id", flat=True)
                )
                for parent in (
                    Adult.objects.for_organization(organization)
                    .filter(
                        id__in=parent_ids,
                        email_updates=True,
                        login_enabled=True,
                    )
                    .distinct()
                ):
                    e = parent.personal_email or parent.org_email
                    if e:
                        recipients.add(e)
            if "mentors" in groups:
                for m in Adult.objects.for_organization(organization).filter(
                    is_mentor=True, mentor_active=True
                ):
                    e = m.personal_email or m.org_email
                    if e:
                        recipients.add(e)

            if not recipients and not test_email:
                messages.error(
                    request,
                    "No recipients found for the selected audience and groups.",
                )
                return self._render(form, program, pk=pk)

            to_send = [test_email] if test_email else sorted(recipients)

            # Determine sender connection (selected sender account, or default)
            selected = form.cleaned_data.get("from_account")
            try:
                connection, from_email, reply_to = get_sender_connection(
                    selected,
                    organization=program.organization if program else organization,
                    for_messaging=True,
                )
            except SenderUnavailableError:
                form.add_error(
                    "from_account",
                    "This sender is no longer available. Reload the page to see current options.",
                )
                return self._render(form, program, pk=pk)
            from programs.utils.notifications import _mark_delivery_tracking

            delivery_organization = (
                program.organization
                if program and program.organization_id == organization.pk
                else organization
            )

            messages_to_send = []
            for addr in to_send:
                email = EmailMultiAlternatives(
                    subject=subject,
                    body=text_body,
                    from_email=from_email,
                    to=[addr],
                    reply_to=[reply_to] if reply_to else None,
                    connection=connection,
                )
                email.attach_alternative(inlined_html_body, "text/html")
                for inline_img in inline_images:
                    email.attach(inline_img.to_mime())
                _mark_delivery_tracking(
                    email,
                    delivery_organization,
                    enabled=not test_email,
                    history_category="program_message",
                    history_initiated_by=request.user,
                    retain_history_body=True,
                )
                messages_to_send.append(email)

            logger.info(
                "ProgramEmail: preparing to send email | to_count=%d | test=%s",
                len(to_send),
                bool(test_email),
            )

            try:
                send_messages_in_background(messages_to_send, connection=connection)
                logger.info(
                    "ProgramEmail: email dispatch queued successfully | to_count=%d",
                    len(to_send),
                )
                messages.success(
                    request,
                    f"Email sent to {len(to_send)} recipient(s){' (test only)' if test_email else ''}.",
                )
                # Redirect back to program detail if coming from there, otherwise stay
                if pk:
                    return redirect("program_detail", pk=pk)
                return redirect("program_messaging")
            except Exception as e:
                logger.error(
                    "ProgramEmail: email send failed | to_count=%d | error=%s",
                    len(to_send),
                    type(e).__name__,
                )
                messages.error(request, f"Failed to send email: {e}")
                return self._render(form, program, pk=pk)

        program = None
        if form.is_bound:
            try:
                prog_val = form.data.get("program")
                if prog_val:
                    program = Program.objects.for_organization(organization).get(
                        pk=prog_val
                    )
            except (Program.DoesNotExist, ValueError):
                program = None
        return self._render(form, program or program_from_url, pk=pk)

    def _render(self, form, program, pk=None):
        organization = getattr(self.request, "organization", None)
        if organization is None:
            raise Http404
        active_assignments = Enrollment.objects.filter(
            organization=organization,
            program__organization=organization,
            student__organization=organization,
            active=True,
            student__graduated=False,
        )
        teams = (
            Team.objects.for_organization(organization)
            .filter(enrollments__in=active_assignments)
            .distinct()
            .order_by("team_type", "number")
        )
        groups = (
            Group.objects.for_organization(organization)
            .select_related("program")
            .filter(
                program__organization=organization,
                program__in=form.fields["program"].queryset,
                enrollments__in=active_assignments,
            )
            .distinct()
            .order_by("name")
        )
        context = {
            "form": form,
            "program": program,
            "teams": teams,
            "groups": groups,
            "is_program_scoped": bool(pk),
            "can_mail_merge": bool(
                program
                and can_user_mail_merge(self.request.user, program, org=organization)
            ),
        }
        return render(self.request, self.template_name, context)


class ProgramStudentMapView(LoginRequiredMixin, View):
    template_name = "programs/map.html"

    def get(self, request, pk):
        org = getattr(request, "organization", None)
        if org is None:
            raise Http404
        program = get_object_or_404(Program.objects.for_organization(org), pk=pk)
        role = get_user_role(request.user, org=request.organization)
        # Active (non-graduated) students enrolled in this program with some
        # address info. Parents and students get the "carpool map" view, so
        # only include students who have consented to directory sharing.
        qs = Student.objects.for_organization(org).filter(
            enrollment__organization=org,
            enrollment__program=program,
            enrollment__active=True,
            graduated=False,
        )
        if role in ("Parent", "Student"):
            qs = qs.filter(directory_consent=True)
        students = (
            qs.distinct()
            .only(
                "preferred_first_name",
                "legal_first_name",
                "last_name",
                "address",
                "city",
                "state",
                "zip_code",
                "phone_number",
                "personal_email",
            )
            .annotate(
                sort_first=Coalesce(
                    NullIf("preferred_first_name", Value("")), "legal_first_name"
                )
            )
            .order_by(Lower("sort_first"), Lower("last_name"))
        )
        rows = []
        addresses = []
        for s in students:
            parts = [s.address or "", s.city or "", s.state or "", s.zip_code or ""]
            addr = ", ".join([p for p in parts if p]).strip(", ")
            if not addr:
                continue
            name = (s.display_name or "").strip()
            rows.append(
                (
                    name or f"Student #{s.pk}",
                    addr,
                    s.phone_number or "",
                    s.personal_email or "",
                )
            )
            addresses.append(addr)
        points = resolve_address_points(addresses) if addresses else {}
        items = [
            {
                "name": name,
                "address": addr,
                "phone": phone,
                "email": email,
                "latitude": points[addr][0] if points.get(addr) else None,
                "longitude": points[addr][1] if points.get(addr) else None,
            }
            for name, addr, phone, email in rows
        ]
        # For parent/student views, show names of students who opted out of
        # directory sharing in an "Unlisted Students" section below the map.
        unlisted = []
        if role in ("Parent", "Student"):
            unlisted_qs = (
                Student.objects.for_organization(org)
                .filter(
                    enrollment__organization=org,
                    enrollment__program=program,
                    enrollment__active=True,
                    graduated=False,
                    directory_consent=False,
                )
                .distinct()
                .only("preferred_first_name", "legal_first_name", "last_name")
                .annotate(
                    sort_first=Coalesce(
                        NullIf("preferred_first_name", Value("")), "legal_first_name"
                    )
                )
                .order_by(Lower("sort_first"), Lower("last_name"))
            )
            for s in unlisted_qs:
                name = (s.display_name or "").strip()
                if name:
                    unlisted.append(name)
        if role in ("Parent", "Student"):
            back_url = reverse("profile_dashboard")
            back_label = "_ Back to Dashboard"
        else:
            back_url = reverse("program_detail", args=[program.pk])
            back_label = "_ Back to Program"
        return render(
            request,
            self.template_name,
            {
                "program": program,
                "items": items,
                "unlisted": unlisted,
                "back_url": back_url,
                "back_label": back_label,
            },
        )


class ProgramSignoutSheetView(LoginRequiredMixin, DynamicReadPermissionMixin, View):
    template_name = "programs/signout_sheet.html"
    section = "programs"

    def get(self, request, pk):
        org = getattr(request, "organization", None)
        if org is None:
            raise Http404
        program = get_object_or_404(Program.objects.for_organization(org), pk=pk)
        # Fetch students enrolled in the program, active first, then inactive
        base_qs = (
            Student.objects.for_organization(org)
            .filter(enrollment__organization=org, enrollment__program=program)
            .select_related("user")
            .annotate(
                sort_first=Lower(
                    Coalesce(
                        NullIf("preferred_first_name", Value("")), "legal_first_name"
                    )
                ),
                sort_last=Lower("last_name"),
            )
        )
        students = list(
            base_qs.filter(
                enrollment__program=program, enrollment__active=True, graduated=False
            )
            .distinct()
            .order_by("sort_first", "sort_last")
        )
        context = {
            "program": program,
            "students": students,
        }
        return render(request, self.template_name, context)


def _signout_tenant_program_or_404(request, program_id):
    organization = getattr(request, "organization", None)
    if organization is None or not organization.is_active:
        raise Http404("Program not found.")
    return get_object_or_404(
        Program.objects.select_related("organization"),
        pk=program_id,
        organization=organization,
    )


class ProgramDigitalSignoutView(LoginRequiredMixin, View):
    """Manage a program's digital sign-out station.

    Lead Mentors and Mentors who can read the program can arm (unlock) the
    station from here, copy its public URL, see whether it's unlocked, and
    review recent recorded sign-outs. Unlocking sets an HttpOnly cookie so the
    login-exempt tablet page at /signout/<id>/ becomes usable.
    """

    template_name = "programs/digital_signout.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            program = _signout_tenant_program_or_404(request, kwargs.get("pk"))
            role = get_user_role(request.user, org=request.organization)
            if role not in ("LeadMentor", "Mentor") or not can_user_read(
                request.user, "programs", program
            ):
                messages.error(
                    request, "You do not have permission to access that section."
                )
                return redirect("home")
        return super().dispatch(request, *args, **kwargs)

    def _ensure_config(self, program):
        config, _ = DigitalSignoutConfig.objects.get_or_create(
            program=program,
            defaults={
                "organization": program.organization,
                "label": f"Digital Sign-out — {program.name}",
            },
        )
        if config.organization_id != program.organization_id:
            raise Http404("Sign-out station not found.")
        return config

    def _recent_signouts(self, program):
        return (
            DigitalSignout.objects.filter(
                organization=program.organization,
                program=program,
                config__organization=program.organization,
                config__program=program,
            )
            .filter(
                Q(student__isnull=True) | Q(student__organization=program.organization)
            )
            .select_related("student", "config")
            .order_by("-signed_at")[:20]
        )

    def post(self, request, pk):
        program = _signout_tenant_program_or_404(request, pk)
        config = self._ensure_config(program)
        action = request.POST.get("action")

        response = redirect(reverse("program_digital_signout", args=[program.pk]))
        if action == "unlock":
            _set_unlocked(response, config)
            messages.success(
                request,
                "Sign-out unlocked. It will stay open on the tablet for 8 hours.",
            )
        elif action == "lock":
            _clear_unlocked(response, config)
            messages.success(request, "Sign-out station locked.")
        elif action in ("mark_present", "mark_absent"):
            self._mark_presence(request, program, action)
        return response

    def _mark_presence(self, request, program, action):
        """Toggle today's present/absent record for a student (PRG handled by post)."""
        status = (
            StudentPresence.ABSENT
            if action == "mark_absent"
            else StudentPresence.PRESENT
        )
        student_id = request.POST.get("student_id")
        student = None
        if student_id:
            student = next(
                (s for s in _active_students(program) if str(s.pk) == str(student_id)),
                None,
            )
        if student is None:
            return
        today = timezone.localdate()
        try:
            with transaction.atomic():
                StudentPresence.objects.update_or_create(
                    organization=program.organization,
                    program=program,
                    student=student,
                    date=today,
                    defaults={"status": status, "marked_by": request.user},
                )
        except IntegrityError:
            if (
                StudentPresence.objects.filter(
                    program=program, student=student, date=today
                )
                .exclude(organization=program.organization)
                .exists()
            ):
                return
            raise
        messages.success(
            request,
            "{} marked {}".format(
                student.display_name, "absent" if action == "mark_absent" else "present"
            ),
        )

    def get(self, request, pk):
        program = _signout_tenant_program_or_404(request, pk)
        config = self._ensure_config(program)
        public_url = reverse("digital_signout", args=[config.pk])
        today = timezone.localdate()
        today_presence = {
            p.student_id: p
            for p in StudentPresence.objects.filter(
                organization=program.organization,
                program=program,
                student__organization=program.organization,
                date=today,
            ).select_related("student")
        }
        presence_students = list(_active_students(program))
        enrollments = list(
            Enrollment.objects.filter(
                organization=program.organization,
                program=program,
                student__organization=program.organization,
                active=True,
            ).prefetch_related(
                Prefetch(
                    "groups",
                    queryset=Group.objects.filter(
                        organization=program.organization, program=program
                    ),
                )
            )
        )
        teams = {
            team.pk: team
            for team in Team.objects.filter(
                organization=program.organization,
                pk__in=[e.team_id for e in enrollments if e.team_id],
            )
        }
        enrollments_by_student = {}
        # These instances are only used for display; omit unsafe team references.
        for enrollment in enrollments:
            enrollment.team = teams.get(enrollment.team_id)
            enrollments_by_student[enrollment.student_id] = enrollment
        for student in presence_students:
            student.today_presence = today_presence.get(student.pk)
            student.program_enrollment = enrollments_by_student.get(student.pk)
        return render(
            request,
            self.template_name,
            {
                "program": program,
                "config": config,
                "is_unlocked": _is_unlocked(request, config),
                "public_url": public_url,
                "recent_signouts": self._recent_signouts(program),
                "presence_students": presence_students,
                "today_presence": today_presence,
            },
        )


class ProgramDigitalSignoutSignatureView(LoginRequiredMixin, View):
    """Serve a decrypted signature PNG image for authorized staff."""

    def get(self, request, program_id, pk):
        program = _signout_tenant_program_or_404(request, program_id)
        role = get_user_role(request.user, org=request.organization)
        if role not in ("LeadMentor", "Mentor") or not can_user_read(
            request.user, "programs", program
        ):
            messages.error(
                request, "You do not have permission to access that section."
            )
            return redirect("home")

        signout = get_object_or_404(
            DigitalSignout,
            pk=pk,
            organization=program.organization,
            program=program,
            config__organization=program.organization,
            config__program=program,
            student__organization=program.organization,
        )
        if not signout.signature:
            raise Http404("No signature image recorded.")

        response = FileResponse(signout.signature.open("rb"), content_type="image/png")
        response["Content-Disposition"] = (
            f'inline; filename="signature_{signout.pk}.png"'
        )
        return response


class ProgramSchoolsView(LoginRequiredMixin, DynamicReadPermissionMixin, View):
    template_name = "programs/schools.html"
    section = "programs"

    def get(self, request, pk):
        org = getattr(request, "organization", None)
        if org is None:
            raise Http404
        program = get_object_or_404(Program.objects.for_organization(org), pk=pk)
        # Active (non-graduated) students enrolled in this program, grouped by school
        students = (
            Student.objects.for_organization(org)
            .filter(
                enrollment__organization=org,
                enrollment__program=program,
                enrollment__active=True,
                graduated=False,
            )
            .distinct()
            .select_related("school")
            .annotate(
                sort_first=Coalesce(
                    NullIf("preferred_first_name", Value("")), "legal_first_name"
                ),
            )
            .order_by("school__name", Lower("sort_first"), Lower("last_name"))
        )
        students_list = list(students)
        grouped = {}
        for s in students_list:
            label = s.school.name if s.school_id else "No School"
            grouped.setdefault(label, []).append(s)
        grouped_items = sorted(
            grouped.items(),
            key=lambda school_and_students: (
                school_and_students[0] == "No School",
                school_and_students[0] or "",
            ),
        )
        schools_count = len([k for k in grouped.keys() if k != "No School"])
        return render(
            request,
            self.template_name,
            {
                "program": program,
                "grouped": grouped_items,
                "total_students": len(students_list),
                "schools_count": schools_count,
            },
        )


_STUDENT_EXPORT_BASE_COLUMNS = ("first_name", "last_name", "grade")
_STUDENT_EXPORT_GROUP_COLUMNS = {
    "contact": (
        "student_email",
        "student_phone",
        "school",
        "graduation_year",
    ),
    "parents": (
        "parent1_first_name",
        "parent1_last_name",
        "parent1_relationship",
        "parent1_specific_relationship",
        "parent1_email",
        "parent1_phone",
        "parent1_email_updates",
        "parent2_first_name",
        "parent2_last_name",
        "parent2_relationship",
        "parent2_specific_relationship",
        "parent2_email",
        "parent2_phone",
        "parent2_email_updates",
    ),
    "balance": ("total_fees", "discount", "payments", "balance_due"),
    "names": ("legal_first_name", "preferred_first_name"),
    "tshirt": ("tshirt_size",),
    "address": ("street_address", "city", "state", "zip_code"),
    "preferences": ("can_receive_texts", "directory_consent"),
}
_STUDENT_EXPORT_COLUMN_HEADERS = {
    "first_name": "First Name",
    "last_name": "Last Name",
    "grade": "Grade",
    "active": "Active",
    "student_email": "Student Email",
    "student_phone": "Student Phone",
    "school": "School",
    "graduation_year": "Graduation Year",
    "parent1_first_name": "Parent 1 First Name",
    "parent1_last_name": "Parent 1 Last Name",
    "parent1_relationship": "Parent 1 Relationship",
    "parent1_specific_relationship": "Parent 1 Specific Relationship",
    "parent1_email": "Parent 1 Email",
    "parent1_phone": "Parent 1 Phone",
    "parent1_email_updates": "Parent 1 Email Updates",
    "parent2_first_name": "Parent 2 First Name",
    "parent2_last_name": "Parent 2 Last Name",
    "parent2_relationship": "Parent 2 Relationship",
    "parent2_specific_relationship": "Parent 2 Specific Relationship",
    "parent2_email": "Parent 2 Email",
    "parent2_phone": "Parent 2 Phone",
    "parent2_email_updates": "Parent 2 Email Updates",
    "total_fees": "Total Fees",
    "discount": "Discount",
    "payments": "Payments",
    "balance_due": "Balance Due",
    "legal_first_name": "Legal First Name",
    "preferred_first_name": "Preferred First Name",
    "tshirt_size": "T-shirt Size",
    "street_address": "Street Address",
    "city": "City",
    "state": "State",
    "zip_code": "ZIP Code",
    "can_receive_texts": "Can Receive Texts",
    "directory_consent": "Directory Consent",
}
_STUDENT_EXPORT_GROUPS = tuple(_STUDENT_EXPORT_GROUP_COLUMNS)
_STUDENT_EXPORT_COLUMN_SECTIONS = (
    (
        "Student name and enrollment",
        _STUDENT_EXPORT_BASE_COLUMNS + ("active",),
    ),
    ("Student contact", _STUDENT_EXPORT_GROUP_COLUMNS["contact"]),
    (
        "Parent/guardian 1",
        _STUDENT_EXPORT_GROUP_COLUMNS["parents"][:7],
    ),
    (
        "Parent/guardian 2",
        _STUDENT_EXPORT_GROUP_COLUMNS["parents"][7:],
    ),
    ("Balance", _STUDENT_EXPORT_GROUP_COLUMNS["balance"]),
    ("Legal and preferred names", _STUDENT_EXPORT_GROUP_COLUMNS["names"]),
    ("T-shirt", _STUDENT_EXPORT_GROUP_COLUMNS["tshirt"]),
    ("Mailing address", _STUDENT_EXPORT_GROUP_COLUMNS["address"]),
    ("Contact preferences", _STUDENT_EXPORT_GROUP_COLUMNS["preferences"]),
)
_STUDENT_EXPORT_MODAL_DEFAULT_COLUMNS = set(
    _STUDENT_EXPORT_BASE_COLUMNS
    + ("active",)
    + tuple(
        column
        for group in ("contact", "parents", "balance")
        for column in _STUDENT_EXPORT_GROUP_COLUMNS[group]
    )
)


def _safe_student_export_text(value):
    """Keep newly added user-entered text columns from being read as formulas."""
    text = value or ""
    if not isinstance(text, str):
        return text
    if text.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
        return f"'{text}"
    return text


def _adult_contact_values(relationship):
    """Return contact columns for one parent/guardian relationship.

    Columns: [first name, last name, relationship, specific relationship,
    email, phone, email-updates]. Blank/No when the relationship (or its
    adult) is missing. Names are split so they can be sorted/filtered in a
    spreadsheet, and follow the portal convention of preferred name first.
    """
    if relationship is None or relationship.adult is None:
        return ["", "", "", "", "", "", "No"]
    adult = relationship.adult
    email = adult.personal_email or adult.org_email or ""
    return [
        adult.preferred_first_name or adult.legal_first_name,
        adult.last_name,
        relationship.get_relationship_to_student_display(),
        relationship.specific_relationship or "",
        email,
        adult.phone_number or "",
        "Yes" if adult.email_updates else "No",
    ]


def _student_export_columns(groups, is_lead=False):
    """Expand legacy group selections into their individual column keys."""
    columns = set(_STUDENT_EXPORT_BASE_COLUMNS)
    if is_lead:
        columns.add("active")
        for group in groups:
            columns.update(_STUDENT_EXPORT_GROUP_COLUMNS[group])
    return columns


def _student_export_headers(columns, is_lead=False):
    """Return headers in the established export order for selected columns."""
    selected = set(columns)
    if not is_lead:
        selected.intersection_update(_STUDENT_EXPORT_BASE_COLUMNS)
    return [
        header
        for column, header in _STUDENT_EXPORT_COLUMN_HEADERS.items()
        if column in selected
    ]


def _student_export_column_sections():
    """Build the individually selectable Lead Mentor modal options."""
    return [
        {
            "title": title,
            "columns": [
                {
                    "key": column,
                    "header": _STUDENT_EXPORT_COLUMN_HEADERS[column],
                    "input_id": "exportColumn"
                    + "".join(part.title() for part in column.split("_")),
                    "checked": column in _STUDENT_EXPORT_MODAL_DEFAULT_COLUMNS,
                }
                for column in columns
            ],
        }
        for title, columns in _STUDENT_EXPORT_COLUMN_SECTIONS
    ]


def _student_export_row(enrollment, program, columns, can_view_sliding, is_lead=False):
    """Return one export row for an enrollment/student and selected columns."""
    student = enrollment.student
    selected = set(columns)
    values = {}
    if "first_name" in selected:
        values["first_name"] = student.preferred_first_name or student.legal_first_name
    if "last_name" in selected:
        values["last_name"] = student.last_name
    if "grade" in selected:
        values["grade"] = student.grade_display or ""

    if is_lead:
        if "active" in selected:
            is_active = bool(enrollment.active and not student.graduated)
            values["active"] = "Yes" if is_active else "No"

    contact_columns = set(_STUDENT_EXPORT_GROUP_COLUMNS["contact"])
    if selected & contact_columns:
        values.update(
            {
                "student_email": student.personal_email or student.org_email or "",
                "student_phone": student.phone_number or "",
                "school": student.school.name if student.school else "",
                "graduation_year": student.graduation_year or "",
            }
        )

    parent_columns = _STUDENT_EXPORT_GROUP_COLUMNS["parents"]
    if selected & set(parent_columns):
        values.update(
            zip(
                parent_columns[:7],
                _adult_contact_values(student.primary_contact_relationship),
            )
        )
        values.update(
            zip(
                parent_columns[7:],
                _adult_contact_values(student.secondary_contact_relationship),
            )
        )

    balance_columns = _STUDENT_EXPORT_GROUP_COLUMNS["balance"]
    if selected & set(balance_columns):
        balance_data = get_student_balance_data(
            student, program, can_view_sliding=can_view_sliding
        )
        values.update(
            zip(
                balance_columns,
                (
                    float(balance_data["total_fees"]),
                    float(balance_data["total_sliding"]),
                    float(balance_data["total_payments"]),
                    float(balance_data["balance"]),
                ),
            )
        )

    if "legal_first_name" in selected:
        values["legal_first_name"] = _safe_student_export_text(student.legal_first_name)
    if "preferred_first_name" in selected:
        values["preferred_first_name"] = _safe_student_export_text(
            student.preferred_first_name
        )

    if "tshirt_size" in selected:
        values["tshirt_size"] = _safe_student_export_text(student.tshirt_size)

    for column, field in (
        ("street_address", "address"),
        ("city", "city"),
        ("state", "state"),
        ("zip_code", "zip_code"),
    ):
        if column in selected:
            values[column] = _safe_student_export_text(getattr(student, field))

    if "can_receive_texts" in selected:
        values["can_receive_texts"] = "Yes" if student.can_receive_texts else "No"
    if "directory_consent" in selected:
        values["directory_consent"] = "Yes" if student.directory_consent else "No"

    return [
        values.get(column, "")
        for column in _STUDENT_EXPORT_COLUMN_HEADERS
        if column in selected
    ]


def _students_xlsx_response(program, headers, rows):
    from programs.utils.spreadsheets import export_xlsx_response

    return export_xlsx_response(
        filename=f"{program.name} - Students.xlsx",
        headers=headers,
        rows=rows,
        sheet_title="Students",
    )


def _students_csv_response(program, headers, rows):
    from programs.utils.spreadsheets import export_csv_response

    return export_csv_response(
        filename=f"{program.name} - Students.csv",
        headers=headers,
        rows=rows,
    )


class ProgramStudentExportView(LoginRequiredMixin, DynamicReadPermissionMixin, View):
    """Export active students in a program as an Excel (.xlsx) or CSV file.

    Lead Mentors can request individual columns via repeated ``?columns=``
    values, or use the legacy grouped ``?groups=`` parameters. Extra columns
    are ignored for non-Lead-Mentor roles, who always get the basic
    name/grade export.
    """

    section = "programs"

    def get(self, request, pk):
        org = getattr(request, "organization", None)
        program = get_object_or_404(Program.objects.for_organization(org), pk=pk)
        user = request.user
        role = get_user_role(user, org=org)
        is_lead = role == "LeadMentor"

        if is_lead and "column_selection" in request.GET:
            columns = {
                column
                for column in request.GET.getlist("columns")
                if column in _STUDENT_EXPORT_COLUMN_HEADERS
            }
            if not columns:
                return HttpResponseBadRequest("Select at least one export column.")
        else:
            groups = set()
            if is_lead:
                requested = []
                for value in request.GET.getlist("groups"):
                    requested.extend(part.strip() for part in value.split(","))
                groups = {
                    group for group in requested if group in _STUDENT_EXPORT_GROUPS
                }
            columns = _student_export_columns(groups, is_lead=is_lead)

        can_view_sliding = False
        if set(_STUDENT_EXPORT_GROUP_COLUMNS["balance"]) & columns:
            can_view_sliding = can_user_read(user, "sliding_scale", org=org)

        enrollments = Enrollment.objects.for_organization(org).filter(program=program)
        if org is not None:
            enrollments = enrollments.filter(student__organization=org)

        if is_lead:
            enrollments = (
                enrollments.select_related(
                    "student",
                    "student__school",
                    "student__primary_contact_relationship__adult",
                    "student__secondary_contact_relationship__adult",
                )
                .annotate(
                    sort_first=Lower(
                        Coalesce(
                            NullIf("student__preferred_first_name", Value("")),
                            "student__legal_first_name",
                        )
                    ),
                    sort_last=Lower("student__last_name"),
                )
                .order_by("sort_first", "sort_last")
            )
        else:
            enrollments = (
                enrollments.filter(active=True, student__graduated=False)
                .select_related(
                    "student",
                    "student__school",
                    "student__primary_contact_relationship__adult",
                    "student__secondary_contact_relationship__adult",
                )
                .annotate(
                    sort_first=Lower(
                        Coalesce(
                            NullIf("student__preferred_first_name", Value("")),
                            "student__legal_first_name",
                        )
                    ),
                    sort_last=Lower("student__last_name"),
                )
                .order_by("sort_first", "sort_last")
            )

        headers = _student_export_headers(columns, is_lead=is_lead)
        rows = [
            _student_export_row(
                enrollment,
                program,
                columns,
                can_view_sliding,
                is_lead=is_lead,
            )
            for enrollment in enrollments
        ]

        if request.GET.get("format", "xlsx").lower() == "csv":
            return _students_csv_response(program, headers, rows)
        return _students_xlsx_response(program, headers, rows)


class ProgramApplicationQuestionMixin:
    model = ProgramApplicationQuestion
    form_class = ProgramApplicationQuestionForm
    template_name = "programs/application_question_form.html"
    permission_required = "programs.change_program"

    def dispatch(self, request, *args, **kwargs):
        self.program = get_object_or_404(
            Program.objects.for_organization(getattr(request, "organization", None)),
            pk=kwargs["pk"],
        )
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        return ProgramApplicationQuestion.objects.for_organization(
            self.program.organization
        ).filter(program=self.program, program__organization=self.program.organization)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        if not kwargs.get("instance"):
            kwargs["instance"] = ProgramApplicationQuestion(
                organization=self.program.organization, program=self.program
            )
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["program"] = self.program
        return context

    def get_success_url(self):
        return reverse("program_edit", args=[self.program.pk])


class ProgramApplicationQuestionCreateView(
    LoginRequiredMixin,
    TenantLeadMentorPermissionRequiredMixin,
    LogFormSaveMixin,
    ProgramApplicationQuestionMixin,
    CreateView,
):
    permission_required = "programs.change_program"


class ProgramApplicationQuestionUpdateView(
    LoginRequiredMixin,
    TenantLeadMentorPermissionRequiredMixin,
    LogFormSaveMixin,
    ProgramApplicationQuestionMixin,
    UpdateView,
):
    pk_url_kwarg = "question_id"
    permission_required = "programs.change_program"


class ProgramDocumentCreateView(
    LogFormSaveMixin,
    LoginRequiredMixin,
    TenantLeadMentorPermissionRequiredMixin,
    CreateView,
):
    """Add a blank document (e.g. PDF) to a Program. Shown on the Program
    settings page so lead mentors can manage them without going through
    the Django admin.
    """

    permission_required = "programs.change_program"
    model = ProgramDocument
    form_class = ProgramDocumentForm
    template_name = "programs/program_document_form.html"

    permission_required = "programs.change_program"

    def dispatch(self, request, *args, **kwargs):
        self.program = get_object_or_404(
            Program.objects.for_organization(getattr(request, "organization", None)),
            pk=kwargs["pk"],
        )
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["program"] = self.program
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["program"] = self.program
        context["is_create"] = True
        return context

    def form_valid(self, form):
        messages.success(self.request, "Document added.")
        return super().form_valid(form)

    def get_success_url(self):
        return reverse("program_detail", args=[self.program.pk])


class ProgramDocumentUpdateView(
    LogFormSaveMixin,
    LoginRequiredMixin,
    TenantLeadMentorPermissionRequiredMixin,
    UpdateView,
):
    permission_required = "programs.change_program"
    model = ProgramDocument
    form_class = ProgramDocumentForm
    template_name = "programs/program_document_form.html"
    pk_url_kwarg = "doc_id"

    def dispatch(self, request, *args, **kwargs):
        self.program = get_object_or_404(
            Program.objects.for_organization(getattr(request, "organization", None)),
            pk=kwargs["pk"],
        )
        return super().dispatch(request, *args, **kwargs)

    def get_object(self, queryset=None):
        return get_object_or_404(
            ProgramDocument.objects.filter(program=self.program),
            pk=self.kwargs["doc_id"],
        )

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["program"] = self.program
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["program"] = self.program
        context["is_create"] = False
        return context

    def form_valid(self, form):
        messages.success(self.request, "Document updated.")
        return super().form_valid(form)

    def get_success_url(self):
        return reverse("program_detail", args=[self.program.pk])


class ProgramDocumentDeleteView(
    LoginRequiredMixin,
    TenantLeadMentorPermissionRequiredMixin,
    View,
):
    """Delete a Program Document. POST-only (with a JS confirm on the
    detail page); GET renders a small confirmation page for safety.
    """

    permission_required = "programs.change_program"
    template_name = "programs/program_document_confirm_delete.html"

    def dispatch(self, request, *args, **kwargs):
        self.program = get_object_or_404(
            Program.objects.for_organization(getattr(request, "organization", None)),
            pk=kwargs["pk"],
        )
        self.document = get_object_or_404(
            ProgramDocument.objects.filter(program=self.program),
            pk=kwargs["doc_id"],
        )
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        return render(
            request,
            self.template_name,
            {"program": self.program, "document": self.document},
        )

    def post(self, request, *args, **kwargs):
        from applications.models import ApplicationDocumentSubmission
        from audit.service import log_deletion

        from ..models import StudentDocument

        organization_id = self.program.organization_id
        with transaction.atomic():
            document = get_object_or_404(
                ProgramDocument.objects.select_for_update().filter(
                    program=self.program,
                    program__organization_id=organization_id,
                ),
                pk=self.document.pk,
            )
            self.document = document
            student_submissions = StudentDocument.objects.filter(
                program_document=document
            )
            list(student_submissions.select_for_update().values_list("pk", flat=True))
            application_submissions = ApplicationDocumentSubmission.objects.filter(
                document=document
            )
            list(
                application_submissions.select_for_update().values_list("pk", flat=True)
            )
            has_foreign_student_submission = student_submissions.exclude(
                student__organization_id=organization_id
            ).exists()
            has_foreign_application_submission = application_submissions.exclude(
                organization_id=organization_id,
                application__organization_id=organization_id,
                application__program__organization_id=organization_id,
            ).exists()
            if has_foreign_student_submission or has_foreign_application_submission:
                messages.error(
                    request,
                    "This document has submissions from another organization and cannot be deleted until reviewed.",
                )
                return redirect("program_detail", pk=self.program.pk)

            name = self.document.name
            log_deletion(
                resource=self.document,
                request=request,
                before={
                    "name": name,
                    "program": str(self.program),
                    "file_name": (
                        self.document.file.name if self.document.file else None
                    ),
                },
                notes=f"Program document deleted from {self.program}.",
            )
            self.document.delete()
        messages.success(request, f"Deleted document \u201c{name}\u201d.")
        return redirect("program_detail", pk=self.program.pk)
