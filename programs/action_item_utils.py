from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from organizations.models import UserOrganizationMembership
from programs.models import ActionItem, ActionItemCompletion, Enrollment, Student
from programs.notification_utils import notification_roles_for_user

ROLE_TO_MEMBERSHIP_ROLE = {
    "student": "Student",
    "parent": "Parent",
    "mentor": "Mentor",
    "lead_mentor": "LeadMentor",
    "alumni": "Alumni",
}


def _matched_students(action_item):
    """Return the Students matched by a student/parent-targeted action item."""
    organization = action_item.organization
    students = Student.objects.for_organization(organization)
    if action_item.target_team_id:
        student_ids = (
            Enrollment.objects.for_organization(organization)
            .filter(team_id=action_item.target_team_id, active=True)
            .values_list("student_id", flat=True)
        )
        students = students.filter(id__in=student_ids)
    elif action_item.target_group_id:
        student_ids = (
            Enrollment.objects.for_organization(organization)
            .filter(groups__id=action_item.target_group_id, active=True)
            .values_list("student_id", flat=True)
        )
        students = students.filter(id__in=student_ids)
    return students.distinct()


def _matched_users(action_item):
    """Return the Users matched by a mentor/lead_mentor/alumni-targeted action item."""
    User = get_user_model()
    membership_role = ROLE_TO_MEMBERSHIP_ROLE.get(action_item.target_role)
    if not membership_role:
        return User.objects.none()
    user_ids = UserOrganizationMembership.objects.filter(
        organization=action_item.organization,
        role=membership_role,
        is_active=True,
        user__is_active=True,
    ).values_list("user_id", flat=True)
    return User.objects.filter(id__in=user_ids)


def action_item_recipients(action_item):
    """Return the recipients matched by ``action_item``.

    For a ``student``/``parent`` target role, returns matched ``Student``
    rows, team/group-scoped via active ``Enrollment`` when a Team or Group is
    set, or the full organization audience when unscoped. For a
    ``mentor``/``lead_mentor``/``alumni`` target role, returns matched
    ``User`` rows via active ``UserOrganizationMembership``.
    """
    User = get_user_model()
    if action_item.target_role in ("student", "parent"):
        return {
            "students": _matched_students(action_item),
            "users": User.objects.none(),
        }
    return {
        "students": Student.objects.none(),
        "users": _matched_users(action_item),
    }


def _valid_email(address):
    if not address:
        return None
    address = address.strip()
    if not address:
        return None
    try:
        validate_email(address)
    except ValidationError:
        return None
    return address


def action_item_email_recipients(action_item):
    """Return the distinct, validated email addresses to notify for ``action_item``.

    For the ``student`` role, notifies the student's own usable address (if
    any) plus any opted-in linked parent(s), since a parent may complete the
    item on the student's behalf. For the ``parent`` role, notifies only the
    opted-in linked parent(s), since the item is addressed to parents. For
    the other roles, notifies the matched users' account email addresses.
    """
    recipients = action_item_recipients(action_item)
    addresses = set()

    for student in recipients["students"]:
        if action_item.target_role == "student":
            address = _valid_email(student.personal_email or student.org_email)
            if address:
                addresses.add(address)
        for parent in student.parents.filter(email_updates=True, login_enabled=True):
            address = _valid_email(parent.personal_email or parent.org_email)
            if address:
                addresses.add(address)

    for user in recipients["users"]:
        address = _valid_email(user.email)
        if address:
            addresses.add(address)

    return sorted(addresses)


def action_item_completion_roster(action_item):
    """Return every recipient matched by ``action_item``, annotated with
    their completion state.

    Unlike ``visible_action_items_for_user``, which only resolves the single
    viewer's own completion, this covers every matched ``Student`` or
    ``User`` so a Lead Mentor can review — and adjust — the full roster.
    Each entry is a dict: ``{"recipient": <Student or User>, "is_completed":
    bool, "completed_by": <User or None>, "completed_at": <datetime or
    None>}``.
    """
    recipients = action_item_recipients(action_item)
    if action_item.target_role in ("student", "parent"):
        matched = list(recipients["students"])
        completions = {
            completion.student_id: completion
            for completion in ActionItemCompletion.objects.filter(
                action_item=action_item, student__in=matched
            ).select_related("completed_by")
        }
    else:
        matched = list(recipients["users"])
        completions = {
            completion.user_id: completion
            for completion in ActionItemCompletion.objects.filter(
                action_item=action_item, user__in=matched
            ).select_related("completed_by")
        }

    roster = []
    for recipient in matched:
        completion = completions.get(recipient.pk)
        roster.append(
            {
                "recipient": recipient,
                "is_completed": completion is not None,
                "completed_by": completion.completed_by if completion else None,
                "completed_at": completion.completed_at if completion else None,
            }
        )
    return roster


def _linked_student(user):
    try:
        return user.student_profile
    except (Student.DoesNotExist, AttributeError):
        return None


def _linked_parent_students(user, organization):
    from programs.models import Adult

    try:
        adult = user.adult_profile
    except (Adult.DoesNotExist, AttributeError):
        return []
    if adult.organization_id != getattr(organization, "pk", organization):
        return []
    return adult.all_students()


def visible_action_items_for_user(user, organization):
    """Return organization action items visible to ``user``.

    Each returned ``ActionItem`` is annotated with ``is_completed``,
    ``completed_by``, ``completed_at``, and (for student/parent-targeted
    items) ``relevant_student`` — the Student whose completion state applies
    to this viewer (the student themself, or a linked parent's student).
    """
    if organization is None:
        return []
    if not getattr(user, "is_authenticated", False) or not user.is_active:
        return []

    roles = notification_roles_for_user(user, organization)
    return _visible_action_items_for_roles(user, organization, roles)


def _visible_action_items_for_roles(user, organization, roles):
    if organization is None:
        return []
    if not roles:
        return []

    # A parent also sees student-targeted items, since they can complete one
    # on behalf of their linked student.
    candidate_roles = set(roles)
    if "parent" in candidate_roles:
        candidate_roles.add("student")

    action_items = (
        ActionItem.objects.for_organization(organization)
        .filter(target_role__in=candidate_roles)
        .select_related("created_by", "target_team", "target_group")
        .order_by("-created_at")
    )

    own_student = _linked_student(user)
    parent_students = {s.pk: s for s in _linked_parent_students(user, organization)}

    results = []
    for action_item in action_items:
        if action_item.target_role in ("student", "parent"):
            matched_student_ids = set(
                _matched_students(action_item).values_list("id", flat=True)
            )
            relevant_student = None
            if own_student is not None and own_student.pk in matched_student_ids:
                relevant_student = own_student
            else:
                for student_id, student in parent_students.items():
                    if student_id in matched_student_ids:
                        relevant_student = student
                        break
            if relevant_student is None:
                continue
            completion = ActionItemCompletion.objects.filter(
                action_item=action_item, student=relevant_student
            ).first()
            action_item.relevant_student = relevant_student
        else:
            matched_user_ids = set(
                _matched_users(action_item).values_list("id", flat=True)
            )
            if user.pk not in matched_user_ids:
                continue
            completion = ActionItemCompletion.objects.filter(
                action_item=action_item, user=user
            ).first()
            action_item.relevant_student = None
        action_item.is_completed = completion is not None
        action_item.completed_by = completion.completed_by if completion else None
        action_item.completed_at = completion.completed_at if completion else None
        results.append(action_item)
    return results
