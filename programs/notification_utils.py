import logging

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from organizations.models import UserOrganizationMembership
from programs.models import Notification, UserNotificationStatus
from programs.utils.contact_email import (
    profile_contact_email,
    unambiguous_local_profile,
)

logger = logging.getLogger(__name__)

MEMBERSHIP_NOTIFICATION_ROLES = {
    "LeadMentor": "lead_mentor",
    "Mentor": "mentor",
    "Parent": "parent",
    "Student": "student",
    "Alumni": "alumni",
}


def notification_roles_for_user(user, organization):
    if organization is None:
        return {"admin"} if user.is_active and user.is_superuser else set()

    membership_roles = list(
        UserOrganizationMembership.objects.filter(
            user=user,
            organization=organization,
            is_active=True,
        ).values_list("role", flat=True)
    )
    if not membership_roles:
        return None
    return {
        MEMBERSHIP_NOTIFICATION_ROLES[role]
        for role in membership_roles
        if role in MEMBERSHIP_NOTIFICATION_ROLES
    }


def visible_notifications_for_user(user, organization):
    if not getattr(user, "is_authenticated", False) or not user.is_active:
        return []

    roles = notification_roles_for_user(user, organization)
    return _visible_notifications_for_roles(user, organization, roles)


def _visible_notifications_for_roles(user, organization, roles):
    if roles is None or (organization is None and not roles):
        return []
    roles = roles or set()

    if organization is None:
        queryset = Notification.objects.filter(
            organization__isnull=True,
            is_platform_wide=True,
        )
    else:
        queryset = Notification.objects.for_organization(organization) | (
            Notification.objects.filter(
                organization__isnull=True,
                is_platform_wide=True,
            )
        )

    read_receipt = UserNotificationStatus.objects.filter(
        user=user,
        notification_id=OuterRef("pk"),
        is_seen=True,
    )
    dismissal = UserNotificationStatus.objects.filter(
        user=user,
        notification_id=OuterRef("pk"),
        is_dismissed=True,
    )
    queryset = (
        queryset.filter(is_active=True)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
        .annotate(
            is_seen=Exists(read_receipt),
            is_dismissed=Exists(dismissal),
        )
        .filter(is_dismissed=False)
        .select_related("created_by", "organization")
        .order_by("-created_at")
    )
    return [
        notification
        for notification in queryset
        if not notification.target_roles
        or roles.intersection(notification.target_roles)
    ]


def unread_notification_count(user, organization):
    # Imported locally to avoid a circular import: action_item_utils imports
    # notification_roles_for_user from this module.
    from programs.action_item_utils import _visible_action_items_for_roles

    if not getattr(user, "is_authenticated", False) or not user.is_active:
        return 0
    roles = notification_roles_for_user(user, organization)

    notification_count = sum(
        not notification.is_seen
        for notification in _visible_notifications_for_roles(user, organization, roles)
    )
    action_item_count = sum(
        not action_item.is_completed
        for action_item in _visible_action_items_for_roles(user, organization, roles)
    )
    return notification_count + action_item_count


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


def notification_email_recipients(notification):
    """Return the distinct, validated email addresses for ``notification``'s audience.

    Mirrors ``action_item_email_recipients``: resolves ``notification.target_roles``
    (or every active member when unset) to active, role-matching users. Tenant
    notices use an unambiguous local profile contact; platform notices retain
    their existing account-email routing.
    """
    User = get_user_model()
    target_roles = notification.target_roles or []
    role_names = [
        role
        for role, notification_role in MEMBERSHIP_NOTIFICATION_ROLES.items()
        if not target_roles or notification_role in target_roles
    ]

    if notification.organization_id is None:
        user_ids = set()
        if not target_roles or "admin" in target_roles:
            user_ids |= set(
                User.objects.filter(is_active=True, is_superuser=True).values_list(
                    "id", flat=True
                )
            )
        if role_names:
            user_ids |= set(
                UserOrganizationMembership.objects.filter(
                    role__in=role_names,
                    is_active=True,
                    user__is_active=True,
                ).values_list("user_id", flat=True)
            )
        users = User.objects.filter(id__in=user_ids)
    else:
        membership_qs = UserOrganizationMembership.objects.filter(
            organization=notification.organization,
            role__in=role_names,
            is_active=True,
            user__is_active=True,
        )
        users = User.objects.filter(
            id__in=membership_qs.values_list("user_id", flat=True)
        ).select_related("adult_profile", "student_profile")

    addresses = set()
    for user in users:
        if notification.organization_id is None:
            address = _valid_email(user.email)
        else:
            profile = unambiguous_local_profile(user, notification.organization_id)
            address = _valid_email(profile_contact_email(profile)) if profile else None
            if not address:
                logger.warning(
                    "Announcement email skipped: missing, ambiguous, or invalid local profile contact user=%s organization=%s.",
                    user.pk,
                    notification.organization_id,
                )
        if address:
            addresses.add(address)
    return sorted(addresses)
