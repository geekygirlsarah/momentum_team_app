"""Staged, ownership-scoped login identities; not connected to authentication."""

import logging

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from organizations.account_lookup import _eligible_login_accounts
from organizations.models import ScopedLoginAddress

logger = logging.getLogger(__name__)


def normalize_login_email(email):
    if not isinstance(email, str):
        raise ValidationError("Enter a valid login email address.")
    normalized = email.strip().casefold()
    if len(normalized) > 254:
        raise ValidationError("Login email addresses must be at most 254 characters.")
    validate_email(normalized)
    return normalized


def reserved_identity_collisions(*, organization_id, email_key):
    return ScopedLoginAddress.objects.filter(
        organization_id=organization_id, email_key=email_key
    )


def _find_identity(email, *, organization_id, platform):
    normalized = normalize_login_email(email)
    matches = list(
        _eligible_login_accounts(organization_id=organization_id, platform=platform)
        .filter(account_ownership__login_email_key=normalized)
        .order_by("pk")[:2]
    )
    if len(matches) > 1:
        logger.warning(
            "Ambiguous scoped login identity; authentication must be denied."
        )
        return None
    if (
        matches
        and reserved_identity_collisions(
            organization_id=organization_id, email_key=normalized
        ).exists()
    ):
        logger.warning("Legacy and reserved login identities overlap; lookup denied.")
        return None
    return matches[0] if matches else None


def find_organization_identity(email, organization):
    if organization is None or organization.pk is None:
        raise ValueError("A saved organization is required.")
    return _find_identity(email, organization_id=organization.pk, platform=False)


def find_platform_identity(email):
    return _find_identity(email, organization_id=None, platform=True)
