from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Value
from django.db.models.functions import Coalesce, Lower, NullIf
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from programs.models import Enrollment, Program, Team
from programs.permission_views import user_is_lead_mentor
from programs.utils.programs import group_programs_by_status

FIRST_STATUS_FIELDS = (
    "first_has_account",
    "first_attached_to_parent_account",
    "first_signed_cr",
    "first_registered_teams",
)
FIRST_STATUS_NO_TEAMS = "None"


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
        .select_related("student", "program", "team")
        .order_by(
            "student__graduated",
            "-active",
            Lower(
                Coalesce(
                    NullIf("student__preferred_first_name", Value("")),
                    "student__legal_first_name",
                )
            ),
            Lower("student__last_name"),
        )
    )


def _organization_teams(organization):
    return list(
        Team.objects.for_organization(organization).order_by("team_type", "number")
    )


def _registered_team_ids(enrollment, teams):
    registered_teams = (enrollment.first_registered_teams or "").strip()
    if registered_teams == FIRST_STATUS_NO_TEAMS:
        return []

    if registered_teams:
        selected_ids = set()
        for team_reference in (entry.strip() for entry in registered_teams.split(",")):
            matches = [
                team
                for team in teams
                if team_reference
                in {
                    str(team.number),
                    f"{team.team_type} {team.number}",
                    str(team),
                }
            ]
            if len(matches) == 1:
                selected_ids.add(matches[0].pk)
        return [team.pk for team in teams if team.pk in selected_ids]

    if enrollment.team_id and any(team.pk == enrollment.team_id for team in teams):
        return [enrollment.team_id]
    return []


def _render_management_page(
    request,
    organization,
    program=None,
    enrollments=None,
    teams=None,
    team_selections=None,
):
    program_groups = group_programs_by_status(_organization_programs(organization))
    if teams is None:
        teams = _organization_teams(organization) if program else []
    for enrollment in enrollments or []:
        if team_selections is None:
            enrollment.first_registered_team_ids = _registered_team_ids(
                enrollment, teams
            )
        else:
            selected_ids = team_selections.get(enrollment.pk, set())
            enrollment.first_registered_team_ids = [
                team.pk for team in teams if str(team.pk) in selected_ids
            ]
    return render(
        request,
        "programs/first_status_management.html",
        {
            "program_groups": program_groups,
            "selected_program": program,
            "enrollments": enrollments or [],
            "teams": teams,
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
            _program_enrollments(organization, program).select_for_update(of=("self",))
        )
        teams = _organization_teams(organization)
        teams_by_id = {str(team.pk): team for team in teams}
        checked_enrollments = {
            field: set(request.POST.getlist(field))
            for field in FIRST_STATUS_FIELDS[:-1]
        }
        team_selections = {}
        invalid_team_choice = False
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
            selected_ids = list(
                dict.fromkeys(
                    request.POST.getlist(f"first_registered_teams_{enrollment.pk}")
                )
            )
            team_selections[enrollment.pk] = {
                team_id for team_id in selected_ids if team_id in teams_by_id
            }
            if any(team_id not in teams_by_id for team_id in selected_ids):
                invalid_team_choice = True

            enrollment.first_registered_teams = (
                ", ".join(
                    f"{teams_by_id[team_id].team_type} {teams_by_id[team_id].number}"
                    for team_id in selected_ids
                    if team_id in teams_by_id
                )
                or FIRST_STATUS_NO_TEAMS
            )
            if len(enrollment.first_registered_teams) > 200:
                invalid_team_list = True

        if invalid_team_choice:
            messages.error(
                request,
                "Select registered teams from your portal settings.",
            )
        if invalid_team_list:
            messages.error(
                request,
                "Registered team names must be 200 characters or fewer.",
            )
        if invalid_team_choice or invalid_team_list:
            return _render_management_page(
                request,
                organization,
                program,
                enrollments,
                teams=teams,
                team_selections=team_selections,
            )

        for enrollment in enrollments:
            enrollment.save(update_fields=FIRST_STATUS_FIELDS)

    messages.success(request, f"FIRST statuses saved for {program.name}.")
    return redirect(f"{reverse('first_status_management')}?program={program.pk}")
