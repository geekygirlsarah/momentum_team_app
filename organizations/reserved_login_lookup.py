"""Staged lookup of reserved addresses; not an authentication mechanism."""

import logging

from django.core.exceptions import ValidationError

from organizations.account_lookup import _eligible_login_accounts
from organizations.login_email_policy import organization_login_email_allowed
from organizations.login_identity import normalize_login_email
from organizations.models import AccountOwnership, ScopedLoginAddress

logger = logging.getLogger(__name__)


def _find_login_address(email, *, organization_id, platform, include_replacement=False):
    key = normalize_login_email(email)
    address = (
        ScopedLoginAddress.objects.select_related("ownership__user", "organization")
        .filter(
            organization_id=organization_id,
            email_key=key,
            **({} if include_replacement else {"is_replacement": False}),
        )
        .first()
    )
    if address is None:
        return None
    owner = address.ownership
    if owner.organization_id != organization_id:
        logger.warning(
            "Reserved login address has inconsistent ownership; lookup denied."
        )
        return None
    try:
        consistent = (
            address.email == address.email.strip()
            and len(address.email) <= 254
            and normalize_login_email(address.email) == address.email_key
        )
    except ValidationError:
        consistent = False
    if not consistent:
        logger.warning("Reserved login address is inconsistent; lookup denied.")
        return None
    if AccountOwnership.objects.filter(
        organization_id=organization_id, login_email_key=key
    ).exists():
        logger.warning("Legacy and reserved login identities overlap; lookup denied.")
        return None
    if (
        not _eligible_login_accounts(organization_id=organization_id, platform=platform)
        .filter(pk=owner.user_id)
        .exists()
    ):
        return None
    if not platform and not organization_login_email_allowed(
        owner.user, address.organization, address.email
    ):
        return None
    return address


def find_organization_login_address(email, organization, *, include_replacement=False):
    """Find a current eligible reservation in a saved organization."""
    if organization is None or organization.pk is None:
        raise ValueError("A saved organization is required.")
    return _find_login_address(
        email,
        organization_id=organization.pk,
        platform=False,
        include_replacement=include_replacement,
    )


def find_platform_login_address(email, *, include_replacement=False):
    """Find a current eligible platform reservation."""
    return _find_login_address(
        email,
        organization_id=None,
        platform=True,
        include_replacement=include_replacement,
    )
