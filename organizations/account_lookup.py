"""Staged, ownership-scoped account lookup for future authentication flows."""

import logging

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.db.models import Exists, OuterRef, Q

from organizations.models import UserOrganizationMembership

logger = logging.getLogger(__name__)


def _eligible_login_accounts(*, organization_id, platform):
    users = get_user_model().objects.filter(
        is_active=True,
        account_ownership__isnull=False,
        account_ownership__organization_id=organization_id,
    )
    if platform:
        users = users.filter(is_superuser=True)
    else:
        memberships = UserOrganizationMembership.objects.filter(
            user_id=OuterRef("pk"), organization_id=organization_id, is_active=True
        )
        users = users.filter(
            is_superuser=False, account_ownership__organization__is_active=True
        ).filter(Exists(memberships))
    return users


def _find_login_account(email, *, organization_id, platform):
    if not isinstance(email, str) or not email.strip():
        raise ValueError("A login email is required.")
    email = email.strip()
    verified_aliases = EmailAddress.objects.filter(
        user_id=OuterRef("pk"), email__iexact=email, verified=True
    )
    users = (
        _eligible_login_accounts(organization_id=organization_id, platform=platform)
        .annotate(has_verified_login_alias=Exists(verified_aliases))
        .filter(Q(email__iexact=email) | Q(has_verified_login_alias=True))
    )

    matches = list(users.order_by("pk")[:2])
    if len(matches) > 1:
        logger.warning(
            "Ambiguous login account in %s scope; authentication must be denied.",
            "platform" if platform else "organization",
        )
        return None
    return matches[0] if matches else None


def find_organization_login_account(email, organization):
    """Find an active member in a saved organization; never fall back to platform."""
    if organization is None or organization.pk is None:
        raise ValueError("A saved organization is required.")
    return _find_login_account(email, organization_id=organization.pk, platform=False)


def find_platform_login_account(email):
    """Find an active platform-owned superuser, never an unassigned account."""
    return _find_login_account(email, organization_id=None, platform=True)
