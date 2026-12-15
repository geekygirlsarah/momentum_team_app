"""Staged reserved-address challenge primitive; not connected to login."""

import json
import logging
import secrets
import uuid
from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from audit.events import AuditEvent
from audit.models import LoginAddressAuditDetail
from audit.service import log_event
from organizations.login_challenge import (
    CHALLENGE_TTL,
    MAX_ATTEMPTS,
    IssuedChallenge,
    _scope,
)
from organizations.login_rate_limit import consume_login_issue_limits
from organizations.models import (
    AccountOwnership,
    Organization,
    ReservedLoginChallenge,
    ScopedLoginAddress,
    UserOrganizationMembership,
)
from organizations.reserved_login_lookup import (
    find_organization_login_address,
    find_platform_login_address,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConsumedReservedChallenge:
    """A consumed code, not an authenticated user or verified address."""

    address_id: int
    ownership_id: int


def _digest(purpose, value):
    return salted_hmac(
        "organizations.reserved_login_challenge." + purpose,
        value,
        algorithm="sha256",
    ).hexdigest()


def _identity_digest(address, *, user_id):
    identity = (
        address.pk,
        address.ownership_id,
        user_id,
        address.organization_id,
        address.kind,
        address.email,
        address.email_key,
        address.is_replacement,
    )
    return _digest(
        "identity", json.dumps(identity, ensure_ascii=True, separators=(",", ":"))
    )


def _lock_eligibility(address):
    get_user_model().objects.select_for_update().get(pk=address.ownership.user_id)
    if address.organization_id is not None:
        Organization.objects.select_for_update().get(pk=address.organization_id)
        list(
            UserOrganizationMembership.objects.select_for_update()
            .filter(
                user_id=address.ownership.user_id,
                organization_id=address.organization_id,
            )
            .order_by("pk")
            .values_list("pk", flat=True)
        )


def issue_reserved_challenge(request, email, *, client_ip, replacement=False):
    """Issue a host/session-bound candidate challenge without sending email."""
    host, organization_id, organization, session_key = _scope(request)
    normalized = consume_login_issue_limits(email, client_ip)
    address = (
        find_organization_login_address(
            normalized, organization, include_replacement=replacement
        )
        if organization is not None
        else find_platform_login_address(normalized, include_replacement=replacement)
    )
    challenge_id = uuid.uuid4()
    code = f"{secrets.randbelow(1000000):06d}"
    ReservedLoginChallenge.objects.create(
        id=challenge_id,
        address=address,
        organization_id_snapshot=organization_id,
        host=host,
        session_digest=_digest("session", session_key),
        identity_digest=(
            _identity_digest(address, user_id=address.ownership.user_id)
            if address is not None
            else _digest("unknown", str(challenge_id))
        ),
        code_digest=_digest("code", f"{challenge_id}:{code}"),
        expires_at=timezone.now() + CHALLENGE_TTL,
    )
    return IssuedChallenge(
        challenge_id, code, address.email if address is not None else None
    )


def activate_reserved_challenge(request, challenge_id, code):
    """Verify and activate an address, with an atomic audit record.

    This remains an internal staged primitive: it does not authenticate a user,
    create a session, or authorize a caller.
    """
    try:
        host, organization_id, organization, session_key = _scope(request)
        challenge_id = uuid.UUID(str(challenge_id))
    except (PermissionDenied, ValueError, TypeError, AttributeError):
        return None
    if (
        not isinstance(code, str)
        or len(code) != 6
        or not code.isascii()
        or not code.isdecimal()
    ):
        code = ""
    eligible = ReservedLoginChallenge.objects.filter(
        pk=challenge_id,
        host=host,
        organization_id_snapshot=organization_id,
        session_digest=_digest("session", session_key),
        expires_at__gt=timezone.now(),
        consumed_at__isnull=True,
    )
    if (
        eligible.filter(attempts__lt=MAX_ATTEMPTS).update(attempts=F("attempts") + 1)
        != 1
    ):
        return None
    with transaction.atomic():
        challenge = eligible.select_for_update().first()
        if challenge is None or challenge.address_id is None:
            return None
        if not constant_time_compare(
            challenge.code_digest, _digest("code", f"{challenge_id}:{code}")
        ):
            return None
        address = (
            ScopedLoginAddress.objects.select_related("ownership")
            .select_for_update()
            .filter(pk=challenge.address_id)
            .first()
        )
        if address is None or not constant_time_compare(
            challenge.identity_digest,
            _identity_digest(address, user_id=address.ownership.user_id),
        ):
            return None
        if address.organization_id != organization_id:
            return None
        _lock_eligibility(address)
        candidate = (
            find_organization_login_address(
                address.email_key, organization, include_replacement=True
            )
            if organization is not None
            else find_platform_login_address(
                address.email_key, include_replacement=True
            )
        )
        if candidate is None or candidate.pk != address.pk:
            return None
        if address.is_replacement:
            current = (
                ScopedLoginAddress.objects.select_for_update()
                .filter(
                    ownership_id=address.ownership_id,
                    kind=address.kind,
                    is_replacement=False,
                )
                .first()
            )
            if current is None:
                return None
            if AccountOwnership.objects.filter(
                organization_id=address.organization_id,
                login_email_key=current.email_key,
            ).exists():
                logger.warning(
                    "Legacy and current login identities overlap; replacement denied."
                )
                return None
            current_snapshot = {"address_id": current.pk, "kind": current.kind}
            event = AuditEvent.LOGIN_ADDRESS_REPLACED
        else:
            current = None
            current_snapshot = None
            event = AuditEvent.LOGIN_ADDRESS_VERIFIED
        if (
            eligible.filter(
                address_id=address.pk,
                attempts__lte=MAX_ATTEMPTS,
                expires_at__gt=timezone.now(),
            ).update(consumed_at=timezone.now())
            != 1
        ):
            return None
        if current is not None:
            current.delete()
        address.is_replacement = False
        address.verified_at = timezone.now()
        address.save(update_fields=["is_replacement", "verified_at"])
        audit = log_event(
            event=event,
            resource=address,
            request=request,
            organization=organization,
            before=current_snapshot,
            after={"ownership_id": address.ownership_id, "kind": address.kind},
        )
        if audit is None:
            raise RuntimeError("Login-address audit logging failed.")
        LoginAddressAuditDetail.objects.create(
            audit_log=audit,
            old_address=current.email if current is not None else None,
            new_address=address.email,
        )
        return address


def verify_reserved_challenge(request, challenge_id, code):
    """Consume a matching challenge; never verify an address or log a user in.

    This test-only result must not be used to authorize an address change or
    session. A future transition must perform those actions atomically with
    challenge consumption and audit logging.
    """
    try:
        host, organization_id, organization, session_key = _scope(request)
        challenge_id = uuid.UUID(str(challenge_id))
    except (PermissionDenied, ValueError, TypeError, AttributeError):
        return None
    if (
        not isinstance(code, str)
        or len(code) != 6
        or not code.isascii()
        or not code.isdecimal()
    ):
        code = ""
    eligible = ReservedLoginChallenge.objects.filter(
        pk=challenge_id,
        host=host,
        organization_id_snapshot=organization_id,
        session_digest=_digest("session", session_key),
        expires_at__gt=timezone.now(),
        consumed_at__isnull=True,
    )
    if (
        eligible.filter(attempts__lt=MAX_ATTEMPTS).update(attempts=F("attempts") + 1)
        != 1
    ):
        return None
    with transaction.atomic():
        challenge = eligible.select_for_update().first()
        if challenge is None or challenge.address_id is None:
            return None
        if not constant_time_compare(
            challenge.code_digest, _digest("code", f"{challenge_id}:{code}")
        ):
            return None
        address = (
            ScopedLoginAddress.objects.select_related("ownership")
            .select_for_update()
            .filter(pk=challenge.address_id)
            .first()
        )
        if address is None or not constant_time_compare(
            challenge.identity_digest,
            _identity_digest(address, user_id=address.ownership.user_id),
        ):
            return None
        candidate = (
            find_organization_login_address(address.email_key, organization)
            if organization is not None
            else find_platform_login_address(address.email_key)
        )
        if candidate is None or candidate.pk != address.pk:
            return None
        if (
            eligible.filter(
                address_id=address.pk,
                attempts__lte=MAX_ATTEMPTS,
                expires_at__gt=timezone.now(),
            ).update(consumed_at=timezone.now())
            != 1
        ):
            return None
        return ConsumedReservedChallenge(address.pk, address.ownership_id)
