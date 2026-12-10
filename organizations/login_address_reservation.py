"""Staged reservations only; not connected to login or verification."""

from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import F

from organizations.login_identity import normalize_login_email
from organizations.models import AccountOwnership, ScopedLoginAddress


def reserve_login_address(ownership, *, kind, email, replacement=False):
    """Reserve an address for an explicitly selected owner, without verifying it.

    The caller must authorize the operation and establish the profile/account
    association independently. This is not a public provisioning endpoint.
    """
    if ownership is None or ownership.pk is None:
        raise ValueError("A saved account ownership is required.")
    if kind not in (ScopedLoginAddress.PERSONAL, ScopedLoginAddress.ORGANIZATION):
        raise ValidationError("Select a valid login address kind.")
    if not isinstance(replacement, bool):
        raise ValidationError("Replacement must be a boolean.")
    key = normalize_login_email(email)
    delivery_email = email.strip()
    if len(delivery_email) > 254:
        raise ValidationError("Login email addresses must be at most 254 characters.")
    with transaction.atomic():
        if connection.vendor == "sqlite":
            # Acquire the SQLite write lock before reading, avoiding lock upgrades.
            pk_field = AccountOwnership._meta.pk.name
            AccountOwnership.objects.filter(pk__isnull=True).update(
                **{pk_field: F(pk_field)}
            )
        owner = AccountOwnership.objects.select_for_update().get(pk=ownership.pk)
        if (
            ScopedLoginAddress.objects.filter(ownership=owner)
            .exclude(organization_id=owner.organization_id)
            .exists()
        ):
            raise ValidationError(
                "Existing login addresses have inconsistent ownership."
            )
        if (
            replacement
            and not ScopedLoginAddress.objects.filter(
                ownership=owner, kind=kind, is_replacement=False
            ).exists()
        ):
            raise ValidationError("A replacement requires an existing login address.")
        return ScopedLoginAddress.objects.create(
            ownership=owner,
            organization_id=owner.organization_id,
            kind=kind,
            email=delivery_email,
            email_key=key,
            is_replacement=replacement,
        )
