"""Verify a Lead Mentor invitation before creating a tenant-owned account."""

import json
import logging
import secrets
import uuid

from django.contrib.auth import SESSION_KEY, get_user_model, login, logout
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import F
from django.db.transaction import TransactionManagementError
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from audit.events import AuditEvent
from audit.models import LoginAddressAuditDetail
from audit.service import log_event
from organizations.login_challenge import CHALLENGE_TTL, MAX_ATTEMPTS
from organizations.login_email_policy import (
    organization_login_email_allowed_for_roles,
)
from organizations.login_identity import normalize_login_email
from organizations.login_rate_limit import consume_login_issue_limits
from organizations.models import (
    AccountOwnership,
    InvitationVerificationChallenge,
    Organization,
    OrganizationInvitation,
    ScopedLoginAddress,
    UserOrganizationMembership,
)
from organizations.scoped_auth_session import bind_authenticated_session
from programs.utils.notifications import send_otp_email

logger = logging.getLogger(__name__)


class InvitationDeliveryError(Exception):
    """A verification message could not be delivered."""


class InvitationIdentityConflict(Exception):
    """The invitation address already has a tenant identity claim."""


def _digest(purpose, value):
    return salted_hmac(
        "organizations.invitation_bootstrap." + purpose, value, algorithm="sha256"
    ).hexdigest()


def _snapshot(invitation):
    return _digest(
        "invitation",
        json.dumps(
            [
                invitation.pk,
                invitation.organization_id,
                invitation.token,
                invitation.email,
                invitation.role,
                invitation.invited_by_id,
                invitation.expires_at.isoformat(),
            ],
            separators=(",", ":"),
        ),
    )


def _eligible(request, invitation):
    org = getattr(request, "organization", None)
    if (
        org is None
        or org.pk != invitation.organization_id
        or not org.is_active
        or not invitation.organization.is_active
        or invitation.role != "LeadMentor"
        or not invitation.is_valid()
        or not invitation.invited_by_id
    ):
        return False
    if not organization_login_email_allowed_for_roles(
        org, ("LeadMentor",), invitation.email
    ):
        return False
    inviters = get_user_model().objects.filter(pk=invitation.invited_by_id)
    if connection.in_atomic_block:
        inviters = inviters.select_for_update()
    inviter = inviters.first()
    if inviter is None:
        return False
    memberships = UserOrganizationMembership.objects.filter(
        user_id=inviter.pk,
        organization_id=org.pk,
        role="LeadMentor",
        is_active=True,
    )
    if connection.in_atomic_block:
        memberships = memberships.select_for_update()
    return bool(inviter.is_active and (inviter.is_superuser or memberships.exists()))


def issue_invitation_code(request, invitation, *, client_ip):
    if connection.in_atomic_block or not connection.get_autocommit():
        raise TransactionManagementError("Invitation delivery requires autocommit.")
    if not request.session.session_key or not _eligible(request, invitation):
        raise PermissionDenied("Invitation verification is unavailable.")
    consume_login_issue_limits(invitation.email, client_ip)
    challenge_id = uuid.uuid4()
    code = f"{secrets.randbelow(1000000):06d}"
    challenge = InvitationVerificationChallenge.objects.create(
        id=challenge_id,
        invitation=invitation,
        host=request.get_host().lower(),
        session_digest=_digest("session", request.session.session_key),
        invitation_digest=_snapshot(invitation),
        code_digest=_digest("code", f"{challenge_id}:{code}"),
        expires_at=timezone.now() + CHALLENGE_TTL,
    )
    try:
        sent = send_otp_email(
            invitation.email,
            code,
            organization=invitation.organization,
            expires_in=f"{int(CHALLENGE_TTL.total_seconds() // 60)} minutes",
        )
        if sent != 1:
            raise InvitationDeliveryError("Invitation code delivery was not confirmed.")
    except Exception as exc:
        InvitationVerificationChallenge.objects.filter(
            pk=challenge.pk, consumed_at__isnull=True
        ).update(consumed_at=timezone.now())
        logger.error("Invitation code delivery failed (error=%s).", type(exc).__name__)
        raise InvitationDeliveryError("Invitation code delivery failed.") from None
    return challenge.pk


def complete_invitation(request, invitation, challenge_id, code):
    if request.user.is_authenticated or SESSION_KEY in request.session:
        raise PermissionDenied("Sign out before accepting an invitation.")
    try:
        challenge_id = uuid.UUID(str(challenge_id))
    except (ValueError, TypeError, AttributeError):
        return False
    if (
        not isinstance(code, str)
        or len(code) != 6
        or not code.isascii()
        or not code.isdecimal()
    ):
        code = ""
    if not request.session.session_key:
        return False

    try:
        with transaction.atomic():
            locked = (
                OrganizationInvitation.objects.select_for_update()
                .filter(pk=invitation.pk)
                .first()
            )
            if locked is None:
                return False
            locked.organization = Organization.objects.select_for_update().get(
                pk=locked.organization_id
            )
            if not _eligible(request, locked):
                return False
            eligible = InvitationVerificationChallenge.objects.filter(
                pk=challenge_id,
                invitation_id=locked.pk,
                host=request.get_host().lower(),
                session_digest=_digest("session", request.session.session_key),
                invitation_digest=_snapshot(locked),
                expires_at__gt=timezone.now(),
                consumed_at__isnull=True,
                attempts__lt=MAX_ATTEMPTS,
            )
            if eligible.update(attempts=F("attempts") + 1) != 1:
                return False
            challenge = InvitationVerificationChallenge.objects.get(pk=challenge_id)
            if not constant_time_compare(
                challenge.code_digest, _digest("code", f"{challenge_id}:{code}")
            ):
                return False
            if (
                InvitationVerificationChallenge.objects.filter(
                    pk=challenge_id,
                    consumed_at__isnull=True,
                    expires_at__gt=timezone.now(),
                ).update(consumed_at=timezone.now())
                != 1
            ):
                return False

            try:
                email_key = normalize_login_email(locked.email)
            except ValidationError:
                return False
            user = get_user_model().objects.create_user(
                username="tenant-" + secrets.token_hex(16), email=""
            )
            try:
                with transaction.atomic():
                    owner = AccountOwnership.objects.create(
                        user=user,
                        organization=locked.organization,
                        login_email=locked.email.strip(),
                        login_email_key=email_key,
                        login_email_verified_at=timezone.now(),
                    )
            except IntegrityError:
                if (
                    AccountOwnership.objects.filter(
                        organization_id=locked.organization_id,
                        login_email_key=email_key,
                    ).exists()
                    or ScopedLoginAddress.objects.filter(
                        organization_id=locked.organization_id, email_key=email_key
                    ).exists()
                ):
                    raise InvitationIdentityConflict from None
                raise
            membership = locked.accept(user)
            for event, resource, notes in (
                (
                    AuditEvent.ACCOUNT_CREATED,
                    user,
                    "Created an invited tenant account.",
                ),
                (
                    AuditEvent.ROLE_CHANGED,
                    membership,
                    "Accepted a Lead Mentor invitation.",
                ),
            ):
                if (
                    log_event(
                        event=event,
                        resource=resource,
                        request=request,
                        organization=locked.organization,
                        notes=notes,
                    )
                    is None
                ):
                    raise RuntimeError("Invitation audit logging failed.")
            audit = log_event(
                event=AuditEvent.LOGIN_ADDRESS_VERIFIED,
                resource=owner,
                request=request,
                organization=locked.organization,
                after={"login_email_verified": True},
                notes="Verified during Lead Mentor invitation acceptance.",
            )
            if audit is None:
                raise RuntimeError("Invitation audit logging failed.")
            LoginAddressAuditDetail.objects.create(
                audit_log=audit, old_address=None, new_address=owner.login_email
            )
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            try:
                bind_authenticated_session(
                    request, expected_identity=(owner.pk, owner.login_email, email_key)
                )
            except PermissionDenied:
                logout(request)
                raise
        return True
    except InvitationIdentityConflict:
        logger.warning(
            "Invitation account creation conflicted with an existing identity."
        )
        return False
