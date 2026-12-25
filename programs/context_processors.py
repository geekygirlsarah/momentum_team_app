from django.urls import Resolver404, resolve

from programs.models import Enrollment, Program
from programs.notification_utils import unread_notification_count
from programs.permission_views import get_user_role


def active_program(request):
    user = getattr(request, "user", None)
    organization = getattr(request, "organization", None)
    if not getattr(user, "is_authenticated", False) or organization is None:
        return {"current_program": None}

    program = None
    program_id = None
    organization_programs = Program.objects.for_organization(organization)
    organization_enrollments = Enrollment.objects.for_organization(organization)

    # 1. Check if we are in a program-specific URL
    try:
        match = resolve(request.path)
        # Check if the view belongs to the programs app and has a 'pk' or 'program_id'
        if match.app_name == "programs" or "programs" in match.view_name:
            if "pk" in match.kwargs and "program" in match.view_name:
                program_id = match.kwargs["pk"]
            elif "program_id" in match.kwargs:
                program_id = match.kwargs["program_id"]
    except Resolver404:
        pass

    # 2. Check session
    if program_id is None:
        program_id = request.session.get("active_program_id")

    # 3. If still no program_id, check if user has only one program
    if program_id is None:
        role = get_user_role(user, org=organization)
        if role == "Parent":
            enrollments = organization_enrollments.filter(
                student__adults__user=user,
                student__organization=organization,
            ).distinct()
            programs = organization_programs.filter(
                enrollment__in=enrollments
            ).distinct()
            if programs.count() == 1:
                program = programs.first()
        elif role == "Student":
            programs = organization_programs.filter(
                enrollment__in=organization_enrollments.filter(
                    student__user=user,
                    student__organization=organization,
                )
            ).distinct()
            if programs.count() == 1:
                program = programs.first()
        elif role == "LeadMentor":
            active_programs = organization_programs.filter(active=True)
            if active_programs.count() == 1:
                program = active_programs.first()

        if program:
            program_id = program.id

    if program_id is not None and not program:
        try:
            program = organization_programs.filter(pk=program_id).first()
        except (TypeError, ValueError):
            pass

    return {
        "current_program": program,
    }


def notification_context(request):
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False):
        return {"unread_notification_count": 0}

    if hasattr(request, "notification_unread_count"):
        count = request.notification_unread_count
    else:
        count = unread_notification_count(
            user,
            getattr(request, "organization", None),
        )
        request.notification_unread_count = count
    return {"unread_notification_count": count}
