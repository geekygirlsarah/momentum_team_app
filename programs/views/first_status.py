from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Value
from django.db.models.functions import Coalesce, Lower, NullIf
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from programs.models import Enrollment, Program
from programs.permission_views import user_is_lead_mentor
from programs.utils.programs import group_programs_by_status

FIRST_STATUS_FIELDS = (
    "first_has_account",
    "first_attached_to_parent_account",
    "first_signed_cr",
    "first_registered_teams",
)


def _organization_programs(organization):
    return (
        Program.objects.for_organization(organization)
        .filter(organization=organization)
        .order_by("name", "pk")
    )


def _selected_program(organization, raw_program_id):
    try:
        program_id = int(raw_program_id)
    except (TypeError, ValueError):
        raise Http404

    return get_object_or_404(
        _organization_programs(organization),
        pk=program_id,
    )


def _program_enrollments(organization, program):
    return (
        Enrollment.objects.for_organization(organization)
        .filter(
            organization=organization,
            program=program,
            program__organization=organization,
            student__organization=organization,
        )
        .select_related("student", "program")
        .order_by(
            Lower(
                Coalesce(
                    NullIf("student__preferred_first_name", Value("")),
                    "student__legal_first_name",
                )
            ),
            Lower("student__last_name"),
        )
    )


def _render_management_page(request, organization, program=None, enrollments=None):
    program_groups = group_programs_by_status(_organization_programs(organization))
    return render(
        request,
        "programs/first_status_management.html",
        {
            "program_groups": program_groups,
            "selected_program": program,
            "enrollments": enrollments or [],
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def first_status_management_view(request):
    organization = getattr(request, "organization", None)
    if organization is None:
        raise Http404
    if not user_is_lead_mentor(request.user, org=organization):
        return redirect("home")

    raw_program_id = (
        request.POST.get("program")
        if request.method == "POST"
        else request.GET.get("program")
    )
    if request.method == "POST" and not raw_program_id:
        messages.error(request, "Select a program before saving FIRST statuses.")
        return redirect("first_status_management")

    program = (
        _selected_program(organization, raw_program_id) if raw_program_id else None
    )
    if request.method == "GET":
        enrollments = _program_enrollments(organization, program) if program else []
        return _render_management_page(request, organization, program, enrollments)

    with transaction.atomic():
        enrollments = list(
            _program_enrollments(organization, program).select_for_update()
        )
        checked_enrollments = {
            field: set(request.POST.getlist(field))
            for field in FIRST_STATUS_FIELDS[:-1]
        }
        invalid_team_list = False
        for enrollment in enrollments:
            enrollment.first_has_account = (
                str(enrollment.pk) in checked_enrollments["first_has_account"]
            )
            enrollment.first_attached_to_parent_account = (
                str(enrollment.pk)
                in checked_enrollments["first_attached_to_parent_account"]
            )
            enrollment.first_signed_cr = (
                str(enrollment.pk) in checked_enrollments["first_signed_cr"]
            )
            enrollment.first_registered_teams = request.POST.get(
                f"first_registered_teams_{enrollment.pk}", ""
            ).strip()
            if len(enrollment.first_registered_teams) > 200:
                invalid_team_list = True

        if invalid_team_list:
            messages.error(
                request,
                "Registered team names must be 200 characters or fewer.",
            )
            return _render_management_page(request, organization, program, enrollments)

        for enrollment in enrollments:
            enrollment.save(update_fields=FIRST_STATUS_FIELDS)

    messages.success(request, f"FIRST statuses saved for {program.name}.")
    return redirect(f"{reverse('first_status_management')}?program={program.pk}")
