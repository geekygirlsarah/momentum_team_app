"""Host-, organization-, and session-bound login-code challenges for scoped login."""

import logging
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, F, OuterRef
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from organizations.login_email_policy import organization_login_email_allowed
from organizations.login_identity import (
    find_organization_identity,
    find_platform_identity,
    normalize_login_email,
    reserved_identity_collisions,
)
from organizations.login_rate_limit import consume_login_issue_limits
from organizations.models import ScopedLoginChallenge, UserOrganizationMembership

logger = logging.getLogger(__name__)
CHALLENGE_TTL = timedelta(minutes=10)
MAX_ATTEMPTS = 5


@dataclass(frozen=True)
class IssuedChallenge:
    challenge_id: uuid.UUID
    code: str = field(repr=False)
    recipient: str | None = field(repr=False)


@dataclass(frozen=True)
class VerifiedChallenge:
    user: AbstractBaseUser = field(repr=False)
    identity: tuple[int, str, str] = field(repr=False)


def _digest(purpose, value):
    return salted_hmac(
        "organizations.login_challenge." + purpose, value, algorithm="sha256"
    ).hexdigest()


def _scope(request):
    session_key = request.session.session_key
    if not session_key:
        raise PermissionDenied("A server-side login session is required.")
    organization = getattr(request, "organization", None)
    if organization is not None and organization.pk is not None:
        return request.get_host().lower(), organization.pk, organization, session_key
    if organization is None and getattr(request, "_is_platform_domain", False):
        return request.get_host().lower(), None, None, session_key
    raise PermissionDenied("A recognized login host is required.")


def _identity_digest(ownership):
    return _digest("identity", f"{ownership.login_email_key}\0{ownership.login_email}")


def _identity_is_consistent(ownership):
    try:
        return normalize_login_email(ownership.login_email) == ownership.login_email_key
    except ValidationError:
        return False


def issue_challenge(request, email, *, client_ip):
    """Create a limited challenge without delivering it."""
    host, organization_id, organization, session_key = _scope(request)
    normalized = consume_login_issue_limits(email, client_ip)
    user = (
        find_organization_identity(normalized, organization)
        if organization is not None
        else find_platform_identity(normalized)
    )
    owner = user.account_ownership if user else None
    if owner is not None and not _identity_is_consistent(owner):
        logger.warning("Scoped login identity is inconsistent; code delivery denied.")
        owner = None
    if (
        owner is not None
        and organization is not None
        and not (
            organization_login_email_allowed(user, organization, owner.login_email)
        )
    ):
        logger.info("Scoped login identity denied by organization email policy.")
        owner = None
    challenge_id = uuid.uuid4()
    code = f"{secrets.randbelow(1000000):06d}"
    ScopedLoginChallenge.objects.create(
        id=challenge_id,
        ownership=owner,
        organization_id_snapshot=organization_id,
        host=host,
        session_digest=_digest("session", session_key),
        identity_digest=(
            _identity_digest(owner) if owner else _digest("unknown", str(challenge_id))
        ),
        code_digest=_digest("code", f"{challenge_id}:{code}"),
        expires_at=timezone.now() + CHALLENGE_TTL,
    )
    return IssuedChallenge(challenge_id, code, owner.login_email if owner else None)


def _verify_challenge(request, challenge_id, code):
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
    now = timezone.now()
    eligible = ScopedLoginChallenge.objects.filter(
        pk=challenge_id,
        host=host,
        organization_id_snapshot=organization_id,
        session_digest=_digest("session", session_key),
        expires_at__gt=now,
        consumed_at__isnull=True,
    )
    if (
        eligible.filter(attempts__lt=MAX_ATTEMPTS).update(attempts=F("attempts") + 1)
        != 1
    ):
        return None
    challenge = ScopedLoginChallenge.objects.select_related("ownership__user").get(
        pk=challenge_id
    )
    owner = challenge.ownership
    if not constant_time_compare(
        challenge.code_digest, _digest("code", f"{challenge_id}:{code}")
    ):
        return None
    if owner is None or not _identity_is_consistent(owner):
        return None
    if not constant_time_compare(challenge.identity_digest, _identity_digest(owner)):
        return None
    if organization is not None and not organization_login_email_allowed(
        owner.user, organization, owner.login_email
    ):
        ScopedLoginChallenge.objects.filter(
            pk=challenge_id, consumed_at__isnull=True
        ).update(consumed_at=timezone.now())
        return None
    selected = eligible.filter(
        expires_at__gt=timezone.now(),
        ownership_id=owner.pk,
        ownership__organization_id=organization_id,
        ownership__user__is_active=True,
        ownership__login_email=owner.login_email,
        ownership__login_email_key=owner.login_email_key,
    ).filter(
        ~Exists(
            reserved_identity_collisions(
                organization_id=organization_id,
                email_key=OuterRef("ownership__login_email_key"),
            )
        )
    )
    if organization_id is None:
        selected = selected.filter(ownership__user__is_superuser=True)
    else:
        memberships = UserOrganizationMembership.objects.filter(
            user_id=OuterRef("ownership__user_id"),
            organization_id=organization_id,
            is_active=True,
        )
        selected = selected.filter(
            ownership__user__is_superuser=False,
            ownership__organization__is_active=True,
        ).filter(Exists(memberships))
    # This attempt has already been counted, including when it is the last one.
    selected = selected.filter(attempts__lte=MAX_ATTEMPTS)
    if (
        ScopedLoginChallenge.objects.filter(
            pk=challenge_id,
            consumed_at__isnull=True,
            pk__in=selected.values("pk"),
        ).update(consumed_at=timezone.now())
        != 1
    ):
        return None
    return VerifiedChallenge(
        user=owner.user,
        identity=(owner.pk, owner.login_email, owner.login_email_key),
    )


def verify_challenge(request, challenge_id, code):
    """Consume one attempt atomically and return the user once, or None."""
    verified = _verify_challenge(request, challenge_id, code)
    return verified.user if verified else None
