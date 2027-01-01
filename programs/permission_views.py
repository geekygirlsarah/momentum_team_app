from django.contrib import messages
from django.contrib.auth.mixins import UserPassesTestMixin
from django.db import models
from django.db.models import F, Q
from django.shortcuts import redirect

from .models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Fee,
    Payment,
    Program,
    RolePermission,
    SlidingScale,
    Student,
)

# Granular order permissions surfaced on the Portal Settings page. Each action
# section uses one column: ``orders-view`` keys off ``can_read`` (seeing the
# order pages); the others key off ``can_write`` (doing the action).
ORDERS_SECTIONS = {
    "orders-view": "view",
    "orders-request": "request",
    "orders-manage": "manage",
    "orders-shipping": "shipping",
}


def _get_role_permission(role, section, org=None, user=None):
    cache = getattr(user, "_request_permission_cache", None)
    key = (getattr(org, "pk", org), role, section)
    if cache is not None:
        role_permissions = cache.setdefault("role_permissions", {})
        if key in role_permissions:
            return role_permissions[key]

    permission = (
        RolePermission.objects.for_organization(org)
        .filter(role=role, section=section)
        .order_by(
            models.Case(models.When(organization__isnull=False, then=0), default=1)
        )
        .first()
    )
    if cache is not None:
        role_permissions[key] = permission
    return permission


def _user_membership_state(user, org):
    """Fetch a user's membership rows once and derive the org-scoped state.

    Returns ``(roles_in_org, has_rows)`` where ``roles_in_org`` is the set of
    active roles held in ``org`` and ``has_rows`` is True when the user has
    any membership rows at all. ``has_rows`` distinguishes members (strictly
    scoped to the org being checked) from legacy accounts with no membership
    rows anywhere (allowed to fall back to profile/group checks).
    """
    from organizations.models import UserOrganizationMembership

    cache = getattr(user, "_request_permission_cache", None)
    if cache is not None:
        rows = cache.get("membership_rows")
    else:
        rows = None
    if rows is None:
        rows = tuple(
            UserOrganizationMembership.objects.filter(user=user).values_list(
                "organization_id", "role", "is_active"
            )
        )
        if cache is not None:
            cache["membership_rows"] = rows
    org_id = getattr(org, "pk", None)
    roles_in_org = {
        role
        for row_org_id, role, is_active in rows
        if org_id is not None and is_active and row_org_id == org_id
    }
    return roles_in_org, bool(rows)


def get_user_role(user, org=None):
    """Determines the role of a user for permission purposes.

    Returns 'LeadMentor', 'Mentor', 'Parent', 'Student', 'Alumni', or None.
    The role is resolved within the supplied organization only; non-superusers
    without organization context have no role.

    Scoping rules:

    - Superusers are lead mentors everywhere.
    - Users with any ``UserOrganizationMembership`` rows are strictly scoped:
      when they hold no active membership in the target org, the role is None
      rather than falling through to global profile/group checks.
    - Users with no membership rows anywhere (accounts predating membership
      sync) keep the legacy Adult/Student profile and group resolution,
      including the org-agnostic LeadMentor group, pending backfill.
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return None

    if user.is_superuser:
        return "LeadMentor"

    if org is None:
        return None

    roles_in_org, has_rows = _user_membership_state(user, org)
    if has_rows:
        # The user belongs to at least one organization: resolve strictly
        # within the target org and never fall back to global flags.
        for role_candidate in (
            "LeadMentor",
            "Mentor",
            "Parent",
            "Alumni",
            "Student",
            "Staff",
        ):
            if role_candidate in roles_in_org:
                return role_candidate
        return None

    # Legacy fallback: no membership rows anywhere — resolve from the
    # Adult/Student profiles and role groups as the portal always has.
    if user.groups.filter(name="LeadMentor").exists():
        return "LeadMentor"

    # Check if the user is linked to an Adult profile
    try:
        adult = user.adult_profile
        if adult.mentor_active and adult.is_mentor:
            return "Mentor"
        if adult.is_parent:
            return "Parent"
        if adult.is_alumni:
            return "Alumni"
    except (Adult.DoesNotExist, AttributeError):
        pass

    # Check if the user is linked to a Student profile.
    # The profile is accessed without assignment intentionally: if the attribute
    # exists the reverse accessor succeeds and we return "Student"; if not,
    # it raises DoesNotExist (or AttributeError for anonymous users) and we fall
    # through to the group-based fallback below.
    try:
        user.student_profile
        return "Student"
    except (Student.DoesNotExist, AttributeError):
        pass

    # Check groups if profile link is missing or doesn't specify
    if user.groups.filter(name="Mentor").exists():
        return "Mentor"
    if user.groups.filter(name="Parent").exists():
        return "Parent"
    if user.groups.filter(name="Student").exists():
        return "Student"

    return None


def _user_adult_flag(user, field, group_name, org=None, role_name=None):
    """True if the user's Adult profile has ``field`` set, the legacy
    ``group_name`` group applies, or the user holds an active membership with
    ``role_name`` in ``org``.

    When the user has any membership rows, only the target organization is
    consulted: no active membership with ``role_name`` there, or missing
    organization context, returns ``False`` rather than falling through to
    global profile/group checks. Users with no membership rows anywhere keep
    the legacy profile/group resolution only when an organization is supplied.
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return False

    if org is None:
        return False

    if role_name:
        roles_in_org, has_rows = _user_membership_state(user, org)
        if has_rows:
            # Member of at least one organization — strictly org-scoped.
            return role_name in roles_in_org

    try:
        adult = user.adult_profile
        if getattr(adult, field):
            # If checking mentor status, also require the mentor to be active
            if field == "is_mentor" and not adult.mentor_active:
                return False
            return True
    except (Adult.DoesNotExist, AttributeError):
        pass
    return user.groups.filter(name=group_name).exists()


def user_is_lead_mentor(user, org=None):
    """True if the user is a Lead Mentor (superuser, active LeadMentor
    UserOrganizationMembership in org, or legacy LeadMentor group for a user
    with no membership rows)."""

    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    if org is None:
        return False
    roles_in_org, has_rows = _user_membership_state(user, org)
    if has_rows:
        # Member of at least one organization — lead only when an active
        # LeadMentor membership exists in the target org.
        return "LeadMentor" in roles_in_org
    return user.groups.filter(name="LeadMentor").exists()


def user_is_parent(user, org=None):
    """True if the user is a parent/guardian, regardless of other Adult flags.

    ``get_user_role`` collapses a multi-role Adult to a single role with Mentor
    taking priority, so parent-only features (Payments page, balance sheets)
    must check this helper rather than the role string.
    """
    return _user_adult_flag(user, "is_parent", "Parent", org=org, role_name="Parent")


def user_is_mentor(user, org=None):
    """True if the user serves as a mentor/volunteer, regardless of other
    Adult flags."""
    return _user_adult_flag(user, "is_mentor", "Mentor", org=org, role_name="Mentor")


def user_is_alumni(user, org=None):
    """True if the user is a program alumni, regardless of other Adult flags."""
    return _user_adult_flag(user, "is_alumni", "Alumni", org=org, role_name="Alumni")


def user_is_mentor_or_lead(user, org=None):
    """True if the user is a Lead Mentor (superuser, active LeadMentor
    UserOrganizationMembership in org, or legacy LeadMentor group for a user
    with no membership rows) or an active mentor. Convenience helper for
    ``user_is_mentor(user) or user_is_lead_mentor(user)`` checks."""
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    if user_is_lead_mentor(user, org=org):
        return True
    return user_is_mentor(user, org=org)


def _object_organization_id(obj):
    if obj is None:
        return None
    organization_id = getattr(obj, "organization_id", None)
    if organization_id is not None:
        return organization_id
    organization = getattr(obj, "organization", None)
    if organization is not None:
        return getattr(organization, "pk", None)
    for relation in ("program", "student", "adult"):
        related = getattr(obj, relation, None)
        if related is not None:
            organization_id = _object_organization_id(related)
            if organization_id is not None:
                return organization_id
    return None


def _object_matches_organization(obj, org):
    if obj is None:
        return True
    object_org_id = _object_organization_id(obj)
    if object_org_id is None:
        return False
    if org is None:
        return True
    return object_org_id == getattr(org, "pk", org)


def _parent_relationships(adult, org):
    if adult is None or org is None:
        return AdultStudentRelationship.objects.none()
    organization_id = getattr(org, "pk", org)
    if adult.organization_id != organization_id:
        return AdultStudentRelationship.objects.none()
    return AdultStudentRelationship.objects.for_organization(org).filter(
        organization_id=organization_id,
        adult_id=adult.pk,
        adult__organization_id=organization_id,
        student__organization_id=organization_id,
    )


def _parent_has_student(adult, student, org):
    if student is None or org is None:
        return False
    organization_id = getattr(org, "pk", org)
    if student.organization_id != organization_id:
        return False
    return _parent_relationships(adult, org).filter(student_id=student.pk).exists()


def _parent_has_program_enrollment(adult, program, org):
    if program is None or org is None:
        return False
    organization_id = getattr(org, "pk", org)
    if program.organization_id != organization_id:
        return False
    return (
        Enrollment.objects.for_organization(org)
        .filter(
            organization_id=organization_id,
            program_id=program.pk,
            program__organization_id=organization_id,
            student__organization_id=organization_id,
            student_id__in=_parent_relationships(adult, org).values("student_id"),
        )
        .exists()
    )


def _travel_object_matches_organization(obj, org):
    if org is None:
        return False
    organization_id = getattr(org, "pk", org)
    if getattr(obj, "organization_id", None) != organization_id:
        return False
    queryset = obj.__class__.objects.for_organization(org).filter(
        pk=obj.pk,
        organization_id=organization_id,
        event__organization_id=organization_id,
    )
    if hasattr(obj, "student_id"):
        queryset = queryset.filter(student__organization_id=organization_id)
    if hasattr(obj, "adult_id"):
        queryset = queryset.filter(adult__organization_id=organization_id)
    return (
        queryset.filter(
            Q(event__program__isnull=True)
            | Q(event__program__organization_id=organization_id)
        )
        .filter(
            Q(departure__isnull=True)
            | Q(
                departure__organization_id=organization_id,
                departure__event_id=F("event_id"),
            )
        )
        .exists()
    )


def can_user_read(user, section, obj=None, org=None):
    if not _object_matches_organization(obj, org):
        return False
    if org is None and obj is not None:
        org = getattr(obj, "organization", None)
        if org is None and hasattr(obj, "program"):
            org = getattr(obj.program, "organization", None)

    role = get_user_role(user, org=org)
    if role == "LeadMentor":
        return True
    if role is None:
        return False
    if section == "travel_details":
        if role != "Mentor":
            return False
        perm = _get_role_permission(role, section, org=org, user=user)
        return perm.can_read if perm else True
    if section == "program_groups" and role != "Mentor":
        return False
    if section == "attendance_export":
        if role != "Mentor":
            return False
        perm = _get_role_permission(role, section, org=org, user=user)
        return perm.can_read if perm else False
    if section == "mail_merge" and role != "Mentor":
        return False

    # Order requests: students and mentors read by default; the 'orders-view'
    # RolePermission row (configured from Portal Settings) lets Lead Mentors
    # revoke read access per role. Parents and alumni never see orders. The
    # action sections ('orders-request'/'-manage'/'-shipping') are write-gated;
    # page access is governed by 'orders-view'. Without the program's 'orders'
    # feature the views 404 first anyway.
    if section in ORDERS_SECTIONS:
        if role not in ("Student", "Mentor"):
            return False
        if section == "orders-view":
            perm = _get_role_permission(role, "orders-view", org=org, user=user)
            return perm.can_read if perm else True
        return True

    # Always allow reading own profile and children
    if obj:
        if isinstance(obj, Student):
            # Own student profile
            if hasattr(user, "student_profile") and obj == user.student_profile:
                return True
            # Own child
            try:
                if _parent_has_student(user.adult_profile, obj, org):
                    return True
            except (Adult.DoesNotExist, AttributeError):
                pass
        if isinstance(obj, Adult):
            # Own adult profile
            if hasattr(user, "adult_profile") and obj == user.adult_profile:
                return True

    is_parent = user_is_parent(user, org=org)

    # Finance sections use the Parent role's permission config for anyone who
    # is a parent, even if they also hold mentor/alumni flags (get_user_role
    # would report those roles instead).
    if is_parent and section in ["payments", "sliding_scale", "fees"]:
        perm = _get_role_permission("Parent", section, org=org, user=user)
        can_read_section = perm.can_read if perm else True
    else:
        perm = _get_role_permission(role, section, org=org, user=user)
        # Default to True for read, except for attendance for mentors
        default_read = True
        if role == "Mentor" and section == "attendance":
            default_read = False
        if role == "Mentor" and section == "mail_merge":
            default_read = False
        if role == "Mentor" and section == "team_assignments":
            default_read = False
        if section == "program_groups":
            default_read = False
        if role == "Mentor" and section in ("badge_award", "badge_manage"):
            default_read = False
        if role == "Student" and section == "outreach":
            default_read = True
        if role == "Alumni" and section == "calendar":
            default_read = False
        can_read_section = perm.can_read if perm else default_read

    # Only Lead Mentors and Parents can view payments/fees/sliding scale
    if section in ["payments", "sliding_scale", "fees"]:
        if role != "LeadMentor" and not is_parent:
            return False

    if not can_read_section:
        return False

    # These program-specific sections are mentor-only and program-scoped.
    if section in ("team_assignments", "program_groups"):
        if role not in ("Mentor", "LeadMentor"):
            return False
        if role == "Mentor" and obj and isinstance(obj, Program):
            if obj.status not in ("Active", "Upcoming"):
                return False

    if section in ("badge_award", "badge_manage"):
        if role not in ("Mentor", "LeadMentor"):
            return False

    # Object-level restriction for Parents — including parents who also carry
    # the mentor/alumni flags — on finance sections. The single-role branches
    # below don't cover dual-role adults, so finance access must always be
    # scoped to the parent's own students.
    if is_parent and obj and section in ["payments", "sliding_scale", "fees"]:
        try:
            adult = user.adult_profile
            if isinstance(obj, Student):
                # Parents can only read their own students
                return _parent_has_student(adult, obj, org)
            if isinstance(obj, Adult):
                # Parents can only read their own profile
                return (
                    obj == adult
                    and org is not None
                    and obj.organization_id == getattr(org, "pk", org)
                )
            if isinstance(obj, (Payment, SlidingScale)):
                # Parents can only read their own students' payments/sliding scale
                return _parent_has_student(adult, obj.student, org)
            if isinstance(obj, Fee):
                # Parents can see fees for programs their students are enrolled in
                return _parent_has_program_enrollment(adult, obj.program, org)
            if isinstance(obj, Program):
                # Parents can see programs their students are enrolled in
                return _parent_has_program_enrollment(adult, obj, org)
        except (Adult.DoesNotExist, AttributeError):
            return False

    # Object-level restriction for Parents, Alumni, and Students
    if role == "Parent" and obj:
        try:
            adult = user.adult_profile
            if isinstance(obj, Student):
                # Parents can only read their own students
                return _parent_has_student(adult, obj, org)
            if isinstance(obj, Adult):
                # Parents can only read their own profile
                return (
                    obj == adult
                    and org is not None
                    and obj.organization_id == getattr(org, "pk", org)
                )
            if isinstance(obj, (Payment, SlidingScale)):
                # Parents can only read their own students' payments/sliding scale
                return _parent_has_student(adult, obj.student, org)
            if isinstance(obj, Fee):
                # Parents can see fees for programs their students are enrolled in
                return _parent_has_program_enrollment(adult, obj.program, org)
            if isinstance(obj, Program):
                # Parents can see programs their students are enrolled in
                return _parent_has_program_enrollment(adult, obj, org)
        except (Adult.DoesNotExist, AttributeError):
            return False
    elif role == "Alumni" and obj:
        try:
            adult = user.adult_profile
            if isinstance(obj, Adult):
                return obj == adult
            if isinstance(obj, Student):
                # Alumni can see their own student record
                return adult.student_record == obj
            if isinstance(obj, Program):
                # Alumni cannot view programs directly
                return False
        except (Adult.DoesNotExist, AttributeError):
            return False
    elif role == "Student" and obj:
        try:
            student = user.student_profile
            if isinstance(obj, Student):
                # Students can only read their own profile
                return obj == student
            if isinstance(obj, Adult):
                # TODO: Design decision — students cannot view adult profiles
                # directly (even their own parents') to keep adult contact
                # information private. Revisit if a "view my guardians" feature
                # is ever added.
                return False
            if isinstance(obj, Program):
                # Students can see programs they are enrolled in
                return obj.enrollment_set.filter(student=student).exists()
        except (Student.DoesNotExist, AttributeError):
            return False
    elif role == "Mentor" and obj:
        if isinstance(obj, Program):
            # Mentors can view current and upcoming programs (e.g. to review
            # rosters before a program starts); past/inactive stay hidden.
            return obj.status in ("Active", "Upcoming")
        if isinstance(obj, Adult):
            # Mentors can only view Parents with a student in an active program
            if not obj.is_parent:
                return False
            return obj.students.filter(enrollment__program__active=True).exists()

    return can_read_section


def can_user_mail_merge(user, program, org=None):
    """Whether a mentor can mail merge for a program they may access."""
    if program is None:
        return False
    org = org or getattr(program, "organization", None)
    organization_id = getattr(org, "pk", org)
    if org is None or program.organization_id != organization_id:
        return False

    role = get_user_role(user, org=org)
    if role == "LeadMentor":
        return True
    return (
        role == "Mentor"
        and can_user_read(user, "mail_merge", org=org)
        and can_user_read(user, "programs", program, org=org)
    )


def can_user_write(user, section, obj=None, org=None):
    if not _object_matches_organization(obj, org):
        return False
    if org is None and obj is not None:
        org = getattr(obj, "organization", None)
        if org is None and hasattr(obj, "program"):
            org = getattr(obj.program, "organization", None)

    role = get_user_role(user, org=org)
    if role == "LeadMentor":
        return True
    if section == "travel_details":
        if role != "Mentor":
            return False
        perm = _get_role_permission(role, section, org=org, user=user)
        return perm.can_write if perm else False
    if role == "Student" and section == "outreach":
        if obj:
            from outreach.models import OutreachEvent, OutreachShift, OutreachSignup

            # A user with the Student group but no linked student profile (e.g.
            # a wiped/never-restored link) can never be a champion. Guard the
            # reverse OneToOne accessor — it raises instead of returning None.
            try:
                student = user.student_profile
            except Student.DoesNotExist:
                student = None
            if isinstance(obj, OutreachEvent):
                return (
                    student is not None
                    and OutreachSignup.objects.filter(
                        shift__event=obj,
                        student=student,
                        role=OutreachSignup.CHAMPION,
                    ).exists()
                )
            if isinstance(obj, OutreachShift):
                return (
                    student is not None
                    and OutreachSignup.objects.filter(
                        shift=obj,
                        student=student,
                        role=OutreachSignup.CHAMPION,
                    ).exists()
                )
        return True
    if role == "Mentor" and section == "outreach":
        return True
    if role is None:
        return False
    if section == "program_groups" and role != "Mentor":
        return False
    if section in ("mail_merge", "attendance_export"):
        return False

    # Travel: students and mentors may sign up (mentors to go along, students
    # as interested passengers); a parent may only act on their own children's
    # signups (approve/decline/undo). Parents never create trips and alumni
    # never write travel at all.
    if role == "Student" and section == "travel":
        return True
    if role == "Mentor" and section == "travel":
        return True
    if role == "Parent" and section == "travel":
        if obj:
            from travel.models import TravelParentChaperoneSignup, TravelSignup

            if isinstance(obj, TravelSignup):
                try:
                    adult = user.adult_profile
                except Adult.DoesNotExist:
                    return False
                return _travel_object_matches_organization(
                    obj, org
                ) and _parent_has_student(adult, obj.student, org)
            if isinstance(obj, TravelParentChaperoneSignup):
                try:
                    adult = user.adult_profile
                except Adult.DoesNotExist:
                    return False
                return obj.adult_id == adult.pk and _travel_object_matches_organization(
                    obj, org
                )
        return False
    if role == "Alumni" and section == "travel":
        return False

    # Order requests: students and mentors may create requests (items) and edit
    # their own items while they are still unassigned to an order; once an item
    # is grouped into an order it can only be changed by a Lead Mentor.
    # Mentors may additionally create and manage their own pending orders
    # (groupings), and - with the 'orders-shipping' toggle - add shipping to
    # placed orders; students never manage orders or add shipping. Parents/
    # alumni never write orders. Each granular RolePermission section (Portal
    # Settings) acts as a master switch for the corresponding action; the
    # per-object ownership rules below still gate individual records.
    if section in ORDERS_SECTIONS:
        if role in ("Parent", "Alumni"):
            return False
        if role not in ("Student", "Mentor"):
            return False
        if role == "Student" and section in (
            "orders-view",
            "orders-manage",
            "orders-shipping",
        ):
            # Students only place item requests; they never manage grouped
            # orders, add shipping, or use the (view-only) section's write
            # column.
            return False
        perm = _get_role_permission(role, section, org=org, user=user)
        if section == "orders-view":
            # Viewing only; the write column mirrors view permission.
            return perm.can_write if perm else True
        if not (perm.can_write if perm else True):
            return False
        if obj:
            from orders.models import Order, OrderItem

            if isinstance(obj, OrderItem):
                if section == "orders-shipping":
                    return False
                if section == "orders-request":
                    return obj.requested_by_id == user.pk and obj.order_id is None
                # orders-manage acts on the item's order

                if obj.order_id:
                    return (
                        obj.order.created_by_id == user.pk
                        and obj.order.status == Order.STATUS_PENDING
                    )
                return False
            if isinstance(obj, Order):
                if section == "orders-request":
                    return False
                if section == "orders-shipping":
                    return True
                # orders-manage
                return (
                    obj.created_by_id == user.pk and obj.status == Order.STATUS_PENDING
                )
        return True

    # Background checks are read-only for every role except Lead Mentors/admins.
    # This must run before the "own profile and children" shortcut below, which
    # would otherwise let parents/mentors/students edit their own clearances.
    if section == "background_checks":
        return False

    if isinstance(obj, Adult) and role != "LeadMentor":
        target_is_platform_admin = bool(
            obj.user_id and getattr(obj.user, "is_superuser", False)
        )
        target_is_lead_mentor = False
        if obj.user_id and obj.organization_id:
            from organizations.models import UserOrganizationMembership

            target_is_lead_mentor = UserOrganizationMembership.objects.filter(
                user_id=obj.user_id,
                organization_id=obj.organization_id,
                role="LeadMentor",
                is_active=True,
            ).exists()
        if target_is_platform_admin or target_is_lead_mentor:
            return False

    # Always allow writing own profile and children (except for protected
    # parent/emergency contact linkages which require Lead Mentor review)
    if obj:
        if isinstance(obj, Student):
            if section == "parents_emergency":
                return False
            # Own student profile
            if hasattr(user, "student_profile") and obj == user.student_profile:
                return True
            # Own child
            try:
                if _parent_has_student(user.adult_profile, obj, org):
                    return True
            except (Adult.DoesNotExist, AttributeError):
                pass
        if isinstance(obj, Adult):
            # Own adult profile
            if hasattr(user, "adult_profile") and obj == user.adult_profile:
                return True

    # Section specific write permission
    perm = _get_role_permission(role, section, org=org)
    can_write_section = perm.can_write if perm else False

    # Only Lead Mentors can write to payments/fees/sliding scale
    if section in ["payments", "sliding_scale", "fees"]:
        if role != "LeadMentor":
            return False

    if role == "Mentor" and section == "student_info":
        return False

    if not can_write_section:
        return False

    # These program-specific sections are mentor-only and program-scoped.
    if section in ("team_assignments", "program_groups"):
        if role not in ("Mentor", "LeadMentor"):
            return False
        if role == "Mentor" and obj and isinstance(obj, Program):
            if obj.status not in ("Active", "Upcoming"):
                return False

    if section in ("badge_award", "badge_manage"):
        if role not in ("Mentor", "LeadMentor"):
            return False

    # Object-level restriction for Parents and Students
    if role == "Parent" and obj:
        try:
            adult = user.adult_profile
            if isinstance(obj, Student):
                return _parent_has_student(adult, obj, org)
            if isinstance(obj, Adult):
                return obj == adult
        except (Adult.DoesNotExist, AttributeError):
            return False
    elif role == "Alumni" and obj:
        try:
            adult = user.adult_profile
            if isinstance(obj, Adult):
                return obj == adult
            # Optionally allow alumni to see their own student record
            if isinstance(obj, Student):
                return adult.student_record == obj
        except (Adult.DoesNotExist, AttributeError):
            return False
    elif role == "Student" and obj:
        try:
            student = user.student_profile
            if isinstance(obj, Student):
                return obj == student
        except (Student.DoesNotExist, AttributeError):
            return False

    return can_write_section


def can_user_delete(user, section, obj=None, org=None):
    """
    Returns True if the user may delete records in the given section.

    Deletion rules are stricter than write rules:
    - LeadMentors can always delete.
    - Mentors are explicitly blocked from deleting attendance records, even if
      they have write (add/edit) access.
    - All other roles follow the same object-level write restrictions but
      deletion is denied if the role cannot write to the section at all.
    """
    if not _object_matches_organization(obj, org):
        return False
    if org is None and obj is not None:
        org = getattr(obj, "organization", None)
        if org is None and hasattr(obj, "program"):
            org = getattr(obj.program, "organization", None)

    role = get_user_role(user, org=org)
    if role == "LeadMentor":
        return True
    if role is None:
        return False
    if section in ("mail_merge", "program_groups"):
        return False

    # Mentors can add/edit attendance but never delete it
    if role == "Mentor" and section == "attendance":
        return False

    # Students can never delete outreach events
    if role == "Student" and section == "outreach":
        return False

    # Only Lead Mentors can delete travel trips
    if section == "travel":
        return False

    # Order requests can only be deleted by Lead Mentors
    if section in ORDERS_SECTIONS:
        return False

    # For all other sections/roles, delete tracks write permission
    return can_user_write(user, section, obj=obj, org=org)


class LeadMentorRequiredMixin(UserPassesTestMixin):
    def test_func(self):
        org = getattr(self.request, "organization", None)
        return user_is_lead_mentor(self.request.user, org=org)

    def handle_no_permission(self):
        if self.request.user.is_authenticated:
            messages.error(
                self.request, "You do not have permission to access that section."
            )
            return redirect("home")
        return super().handle_no_permission()


class TeamAssignmentPermissionMixin(UserPassesTestMixin):
    """Allows LeadMentors always, and Mentors only for active/upcoming programs
    when they have ``team_assignments`` write permission."""

    def test_func(self):
        user = self.request.user
        # Need program pk from URL kwargs (``pk``)
        pk = self.kwargs.get("pk") or self.kwargs.get("program_id")
        if pk is None:
            # Fallback: deny if we cannot resolve program context
            return False
        from programs.models import Program

        org = getattr(self.request, "organization", None)
        try:
            program = Program.objects.for_organization(org).get(pk=pk)
        except Program.DoesNotExist:
            return False
        org = org or getattr(program, "organization", None)
        return can_user_write(user, "team_assignments", program, org=org)

    def handle_no_permission(self):
        if self.request.user.is_authenticated:
            messages.error(
                self.request, "You do not have permission to access that section."
            )
            return redirect("home")
        return super().handle_no_permission()


class MentorOrLeadMentorRequiredMixin(UserPassesTestMixin):
    def test_func(self):
        org = getattr(self.request, "organization", None)
        return user_is_mentor_or_lead(self.request.user, org=org)

    def handle_no_permission(self):
        if self.request.user.is_authenticated:
            messages.error(
                self.request, "You do not have permission to access that section."
            )
            return redirect("home")
        return super().handle_no_permission()


class StudentMentorOrLeadMentorRequiredMixin(UserPassesTestMixin):
    def test_func(self):
        org = getattr(self.request, "organization", None)
        return get_user_role(self.request.user, org=org) in (
            "Student",
            "Mentor",
            "LeadMentor",
        )

    def handle_no_permission(self):
        if self.request.user.is_authenticated:
            messages.error(
                self.request, "You do not have permission to access that section."
            )
            return redirect("home")
        return super().handle_no_permission()


class PassUserToFormMixin:
    """
    Mixin to pass the current user to the form's kwargs.
    Used by AdultForm to restrict field access.
    """

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        kwargs["organization"] = getattr(self.request, "organization", None)
        return kwargs


def __getattr__(name):
    if name in (
        "PortalAgreementView",
        "PortalEmailSettingsView",
        "PortalKioskView",
        "PortalLeadMentorView",
        "PortalPermissionsUpdateView",
        "PortalSettingsView",
        "PortalSlidingScaleSettingsView",
        "PortalTeamView",
    ):
        from .views import portal_settings

        return getattr(portal_settings, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
