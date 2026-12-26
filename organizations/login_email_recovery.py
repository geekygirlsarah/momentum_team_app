"""Staged login-email replacement and independently reviewed recovery."""

import json
import logging
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import F, Q
from django.db.transaction import TransactionManagementError
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from audit.events import AuditEvent
from audit.models import LoginAddressAuditDetail
from audit.service import log_event
from organizations.login_challenge import (
    CHALLENGE_TTL,
    MAX_ATTEMPTS,
    _scope,
    _verify_challenge,
)
from organizations.login_email_policy import (
    organization_login_email_allowed_for_roles,
)
from organizations.login_identity import normalize_login_email
from organizations.login_rate_limit import consume_login_issue_limits
from organizations.models import (
    AccountOwnership,
    LoginEmailChangeRequest,
    LoginEmailRecoveryChallenge,
    Organization,
    OrganizationLoginIdentityClaim,
    PlatformLoginIdentityClaim,
    ScopedLoginAddress,
    UserOrganizationMembership,
)
from organizations.scoped_auth_session import (
    SESSION_BINDING_KEY,
    _eligible_ownership,
)
from organizations.scoped_auth_session import (
    _identity_digest as _session_identity_digest,
)
from organizations.scoped_auth_session import (
    _session_user_matches,
)
from programs.permission_views import get_user_role
from programs.utils.notifications import send_otp_email, send_templated_notification

RECOVERY_TTL = timedelta(days=7)
LEAD_MENTOR_RECOVERY_WAIT = timedelta(hours=24)
logger = logging.getLogger(__name__)


class RecoveryCodeDeliveryError(Exception):
    """The proposed-address recovery code could not be delivered safely."""


class RecoveryNoticeDeliveryError(Exception):
    """The notification to the existing login address could not be delivered."""


class RecoveryWaitingPeriod(Exception):
    """An approved recovery is waiting before its replacement code can be issued."""

    def __init__(self, recovery_id):
        self.recovery_id = recovery_id
        super().__init__("The recovery waiting period has not elapsed.")


@dataclass(frozen=True)
class IssuedRecoveryCode:
    recovery_id: int
    challenge_id: uuid.UUID
    code: str = field(repr=False)
    recipient: str = field(repr=False)


def _digest(purpose, value):
    return salted_hmac(
        "organizations.login_email_recovery." + purpose,
        value,
        algorithm="sha256",
    ).hexdigest()


def _scope_context(request):
    host, organization_id, organization, session_key = _scope(request)
    return host, organization_id, organization, session_key, organization_id is None


def _require_authenticated_actor(request):
    user = getattr(request, "user", None)
    if (
        user is None
        or not getattr(user, "is_active", False)
        or not _session_user_matches(request, require_key=True)
    ):
        raise PermissionDenied("An active authenticated account is required.")
    if connection.in_atomic_block:
        user = (
            get_user_model()
            .objects.select_for_update()
            .filter(pk=user.pk, is_active=True)
            .first()
        )
        if user is None:
            raise PermissionDenied("An active authenticated account is required.")
    return user


def _owner_is_eligible(owner):
    user = owner.user
    if not user.is_active:
        return False
    if owner.organization_id is None:
        return bool(user.is_superuser)
    if user.is_superuser:
        return False
    organization_query = Organization.objects.filter(
        pk=owner.organization_id, is_active=True
    )
    membership_query = UserOrganizationMembership.objects.filter(
        user_id=user.pk,
        organization_id=owner.organization_id,
        is_active=True,
    )
    if connection.in_atomic_block:
        organization_query = organization_query.select_for_update()
        membership_query = membership_query.select_for_update()
    return (
        organization_query.first() is not None and membership_query.first() is not None
    )


def _authorize_staff_action(request, owner):
    actor = _require_authenticated_actor(request)
    _, scope_organization_id, _, _, platform_domain = _scope_context(request)
    if owner.organization_id is None:
        if not (platform_domain and actor.is_superuser):
            raise PermissionDenied(
                "Platform-account recovery requires platform access."
            )
        return actor
    if actor.is_superuser:
        if not platform_domain:
            raise PermissionDenied("Platform administration requires the root domain.")
        return actor
    lead_membership = UserOrganizationMembership.objects.filter(
        user_id=actor.pk,
        organization_id=owner.organization_id,
        role="LeadMentor",
        is_active=True,
    )
    if connection.in_atomic_block:
        lead_membership = lead_membership.select_for_update()
    if (
        scope_organization_id != owner.organization_id
        or get_user_role(actor, owner.organization) != "LeadMentor"
        or lead_membership.first() is None
    ):
        raise PermissionDenied(
            "Recovery is limited to Lead Mentors in the account's organization."
        )
    return actor


def _authorize_reviewer(request, recovery):
    actor = _authorize_staff_action(request, recovery.ownership)
    if actor.pk == recovery.requested_by_id:
        raise PermissionDenied("A recovery requester cannot review their own request.")
    if _owner_is_lead_mentor(recovery.ownership) and not (
        actor.is_superuser and _scope_context(request)[4]
    ):
        raise PermissionDenied(
            "Lead Mentor recovery requires review by a platform superuser."
        )
    return actor


def _owner_is_lead_mentor(owner):
    return (
        owner.organization_id is not None
        and UserOrganizationMembership.objects.filter(
            user_id=owner.user_id,
            organization_id=owner.organization_id,
            role="LeadMentor",
            is_active=True,
        ).exists()
    )


def _send_old_address_recovery_notice(owner):
    try:
        sent = send_templated_notification(
            subject="Security notice: login-address recovery requested",
            template_name="organizations/email/login_address_recovery_notice.html",
            context={},
            recipient_list=[owner.login_email],
            from_email=settings.DEFAULT_FROM_EMAIL,
            organization=None,
            track_delivery=False,
            return_delivery_count=True,
        )
    except Exception as exc:
        logger.error(
            "Staff-assisted recovery notice delivery failed (error=%s).",
            type(exc).__name__,
        )
        raise RecoveryNoticeDeliveryError(
            "The existing login address could not be notified."
        ) from None
    if sent != 1:
        logger.error("Staff-assisted recovery notice delivery was not confirmed.")
        raise RecoveryNoticeDeliveryError(
            "The existing login address could not be notified."
        )


def _login_email_allowed_for_owner(owner, email):
    if owner.organization_id is None:
        return True
    roles = UserOrganizationMembership.objects.filter(
        user_id=owner.user_id,
        organization_id=owner.organization_id,
        is_active=True,
    ).values_list("role", flat=True)
    return organization_login_email_allowed_for_roles(owner.organization, roles, email)


def _owner_identity_digest(owner):
    snapshot = (
        owner.pk,
        owner.user_id,
        owner.organization_id,
        owner.login_email,
        owner.login_email_key,
        (
            owner.login_email_verified_at.isoformat()
            if owner.login_email_verified_at
            else None
        ),
    )
    return _digest(
        "old-identity", json.dumps(snapshot, ensure_ascii=True, separators=(",", ":"))
    )


def _recovery_identity_digest(recovery):
    snapshot = (
        recovery.pk,
        recovery.ownership_id,
        recovery.organization_id_snapshot,
        recovery.mode,
        recovery.status,
        recovery.new_email,
        recovery.new_email_key,
        recovery.old_identity_digest,
        recovery.requested_by_id,
        recovery.reviewed_by_id,
    )
    return _digest(
        "request-identity",
        json.dumps(snapshot, ensure_ascii=True, separators=(",", ":")),
    )


def _recovery_actors_present(recovery):
    if recovery.requested_by_id is None:
        return False
    return not (
        recovery.mode == LoginEmailChangeRequest.STAFF_ASSISTED
        and recovery.status == LoginEmailChangeRequest.PENDING_VERIFICATION
        and recovery.reviewed_by_id is None
    )


def _expire_recovery(recovery):
    recovery.status = LoginEmailChangeRequest.EXPIRED
    recovery.save(update_fields=["status"])
    LoginEmailRecoveryChallenge.objects.filter(
        recovery=recovery, consumed_at__isnull=True
    ).update(consumed_at=timezone.now())


def _expire_recovery_by_id(recovery_id):
    with transaction.atomic():
        recovery = (
            LoginEmailChangeRequest.objects.select_for_update()
            .filter(
                pk=recovery_id,
                status__in=(
                    LoginEmailChangeRequest.PENDING_REVIEW,
                    LoginEmailChangeRequest.PENDING_VERIFICATION,
                ),
            )
            .first()
        )
        if recovery is not None:
            _expire_recovery(recovery)


def _expire_stale_requests(organization_id, *, owner_id, email_key):
    LoginEmailChangeRequest.objects.filter(
        organization_id_snapshot=organization_id,
        status__in=(
            LoginEmailChangeRequest.PENDING_REVIEW,
            LoginEmailChangeRequest.PENDING_VERIFICATION,
        ),
    ).filter(Q(ownership_id=owner_id) | Q(new_email_key=email_key)).filter(
        Q(expires_at__lte=timezone.now())
        | Q(requested_by__isnull=True)
        | Q(
            mode=LoginEmailChangeRequest.STAFF_ASSISTED,
            status=LoginEmailChangeRequest.PENDING_VERIFICATION,
            reviewed_by__isnull=True,
        )
    ).update(
        status=LoginEmailChangeRequest.EXPIRED
    )


def _validate_current_login_identity(owner):
    if not owner.login_email or not owner.login_email_key:
        raise ValidationError("The account has no existing login address to replace.")
    try:
        normalized = normalize_login_email(owner.login_email)
    except ValidationError:
        raise ValidationError("The current login identity is inconsistent.") from None
    if normalized != owner.login_email_key:
        raise ValidationError("The current login identity is inconsistent.")


def _validate_candidate(owner, email):
    email_key = normalize_login_email(email)
    delivery_email = email.strip()
    if len(delivery_email) > 254:
        raise ValidationError("Login email addresses must be at most 254 characters.")
    if email_key == owner.login_email_key:
        raise ValidationError(
            "The replacement must differ from the current login address."
        )
    if not _login_email_allowed_for_owner(owner, delivery_email):
        raise ValidationError(
            "The replacement address does not comply with the organization's login policy."
        )

    if owner.organization_id is None:
        claimed = PlatformLoginIdentityClaim.objects.filter(
            email_key=email_key
        ).exists()
        reserved = ScopedLoginAddress.objects.filter(
            organization__isnull=True, email_key=email_key
        ).exists()
    else:
        claimed = OrganizationLoginIdentityClaim.objects.filter(
            organization_id=owner.organization_id, email_key=email_key
        ).exists()
        reserved = ScopedLoginAddress.objects.filter(
            organization_id=owner.organization_id, email_key=email_key
        ).exists()
    if claimed or reserved:
        raise ValidationError(
            "The replacement address is unavailable in this account scope."
        )
    return delivery_email, email_key


def _require_bound_owner(request):
    actor = _require_authenticated_actor(request)
    _, organization_id, _, _, platform = _scope_context(request)
    binding = request.session.get(SESSION_BINDING_KEY)
    owner_tuple = _eligible_ownership(actor, organization_id, platform)
    if (
        owner_tuple is None
        or not isinstance(binding, dict)
        or binding.get("host") != request.get_host().lower()
        or binding.get("organization_id") != organization_id
        or binding.get("user_id") != str(actor.pk)
        or binding.get("ownership_id") != owner_tuple[0]
        or not constant_time_compare(
            str(binding.get("identity_digest", "")),
            _session_identity_digest(owner_tuple),
        )
    ):
        raise PermissionDenied("A bound scoped account session is required.")
    owner = (
        AccountOwnership.objects.select_related("user")
        .filter(pk=owner_tuple[0], user_id=actor.pk)
        .first()
    )
    if owner is None or not _owner_is_eligible(owner):
        raise PermissionDenied("The account is not eligible for self-service recovery.")
    return owner


def _recovery_event(request, recovery, event, *, before=None, after=None):
    audit = log_event(
        event=event,
        resource=recovery,
        request=request,
        organization=recovery.ownership.organization,
        before=before,
        after=after,
    )
    if audit is None:
        raise RuntimeError("Login-address recovery audit logging failed.")
    return audit


def _issue_recovery_code(request, recovery_id, *, client_ip):
    if connection.in_atomic_block or not connection.get_autocommit():
        raise TransactionManagementError(
            "Recovery-code issuance requires database autocommit."
        )
    _require_authenticated_actor(request)
    host, organization_id, _, session_key, _ = _scope_context(request)
    recovery = (
        LoginEmailChangeRequest.objects.select_related("ownership__user")
        .filter(
            pk=recovery_id,
            status=LoginEmailChangeRequest.PENDING_VERIFICATION,
            expires_at__gt=timezone.now(),
        )
        .first()
    )
    if recovery is None:
        return None
    owner = recovery.ownership
    if (
        not _recovery_actors_present(recovery)
        or not _owner_is_eligible(owner)
        or not constant_time_compare(
            _owner_identity_digest(owner), recovery.old_identity_digest
        )
    ):
        _expire_recovery_by_id(recovery.pk)
        return None
    if not _actor_can_complete(request, recovery, owner):
        raise PermissionDenied("The recovery request is not available to this account.")
    if (
        recovery.mode == LoginEmailChangeRequest.STAFF_ASSISTED
        and _owner_is_lead_mentor(owner)
        and timezone.now() < recovery.created_at + LEAD_MENTOR_RECOVERY_WAIT
    ):
        raise RecoveryWaitingPeriod(recovery.pk)
    _validate_candidate(owner, recovery.new_email)
    consume_login_issue_limits(recovery.new_email, client_ip)

    with transaction.atomic():
        recovery = (
            LoginEmailChangeRequest.objects.select_for_update()
            .select_related("ownership__user")
            .filter(
                pk=recovery_id,
                status=LoginEmailChangeRequest.PENDING_VERIFICATION,
                expires_at__gt=timezone.now(),
            )
            .first()
        )
        if recovery is None:
            return None
        owner = (
            AccountOwnership.objects.select_for_update()
            .select_related("user")
            .filter(pk=recovery.ownership_id)
            .first()
        )
        if (
            owner is None
            or not _recovery_actors_present(recovery)
            or not _owner_is_eligible(owner)
            or not constant_time_compare(
                _owner_identity_digest(owner), recovery.old_identity_digest
            )
        ):
            _expire_recovery(recovery)
            return None
        if not _actor_can_complete(request, recovery, owner):
            return None
        if (
            recovery.mode == LoginEmailChangeRequest.STAFF_ASSISTED
            and _owner_is_lead_mentor(owner)
            and timezone.now() < recovery.created_at + LEAD_MENTOR_RECOVERY_WAIT
        ):
            raise RecoveryWaitingPeriod(recovery.pk)
        _validate_candidate(owner, recovery.new_email)
        LoginEmailRecoveryChallenge.objects.filter(
            recovery=recovery, consumed_at__isnull=True
        ).update(consumed_at=timezone.now())
        challenge_id = uuid.uuid4()
        code = f"{secrets.randbelow(1000000):06d}"
        LoginEmailRecoveryChallenge.objects.create(
            id=challenge_id,
            recovery=recovery,
            organization_id_snapshot=organization_id,
            host=host,
            session_digest=_digest("session", session_key),
            identity_digest=_recovery_identity_digest(recovery),
            code_digest=_digest("code", f"{challenge_id}:{code}"),
            expires_at=timezone.now() + CHALLENGE_TTL,
        )
        return IssuedRecoveryCode(
            recovery_id=recovery.pk,
            challenge_id=challenge_id,
            code=code,
            recipient=recovery.new_email,
        )


def issue_login_email_recovery_code(request, recovery_id, *, client_ip):
    """Issue or reissue a rate-limited code to an approved recovery address."""
    return _issue_recovery_code(request, recovery_id, client_ip=client_ip)


def _create_recovery(request, owner, email, email_key, *, mode, actor):
    now = timezone.now()
    _expire_stale_requests(
        owner.organization_id, owner_id=owner.pk, email_key=email_key
    )
    try:
        with transaction.atomic():
            recovery = LoginEmailChangeRequest.objects.create(
                ownership=owner,
                organization_id_snapshot=owner.organization_id,
                mode=mode,
                status=(
                    LoginEmailChangeRequest.PENDING_VERIFICATION
                    if mode == LoginEmailChangeRequest.SELF_SERVICE
                    else LoginEmailChangeRequest.PENDING_REVIEW
                ),
                new_email=email,
                new_email_key=email_key,
                old_identity_digest=_owner_identity_digest(owner),
                requested_by=actor,
                expires_at=now + RECOVERY_TTL,
            )
            _recovery_event(
                request,
                recovery,
                AuditEvent.LOGIN_ADDRESS_RECOVERY_REQUESTED,
                after={
                    "ownership_id": owner.pk,
                    "mode": mode,
                    "status": recovery.status,
                },
            )
            if mode == LoginEmailChangeRequest.STAFF_ASSISTED:
                _send_old_address_recovery_notice(owner)
            return recovery
    except IntegrityError:
        raise ValidationError(
            "An active recovery or a matching pending address already exists."
        ) from None


def start_self_service_login_email_change(
    request, current_challenge_id, current_code, new_email, *, client_ip
):
    """Verify the existing address and issue a code for its replacement."""
    owner = _require_bound_owner(request)
    _validate_current_login_identity(owner)
    delivery_email, email_key = _validate_candidate(owner, new_email)
    original_identity_digest = _owner_identity_digest(owner)
    with transaction.atomic():
        verified = _verify_challenge(request, current_challenge_id, current_code)
        if (
            verified is None
            or verified.identity != (owner.pk, owner.login_email, owner.login_email_key)
            or verified.user.pk != owner.user_id
        ):
            return None
        owner = (
            AccountOwnership.objects.select_for_update()
            .select_related("user")
            .get(pk=owner.pk)
        )
        if (
            not _owner_is_eligible(owner)
            or owner.login_email_verified_at is None
            or not constant_time_compare(
                _owner_identity_digest(owner),
                original_identity_digest,
            )
        ):
            return None
        _validate_current_login_identity(owner)
        _validate_candidate(owner, delivery_email)
        recovery = _create_recovery(
            request,
            owner,
            delivery_email,
            email_key,
            mode=LoginEmailChangeRequest.SELF_SERVICE,
            actor=owner.user,
        )
        recovery_id = recovery.pk
    return _issue_recovery_code(request, recovery_id, client_ip=client_ip)


def request_login_email_recovery(request, ownership_id, new_email):
    """Create a staff-assisted replacement request awaiting separate review."""
    actor = _require_authenticated_actor(request)
    _scope_context(request)
    with transaction.atomic():
        owner = (
            AccountOwnership.objects.select_for_update()
            .select_related("user")
            .filter(pk=ownership_id)
            .first()
        )
        if owner is None or not _owner_is_eligible(owner):
            raise PermissionDenied("The selected account is not eligible for recovery.")
        _authorize_staff_action(request, owner)
        _validate_current_login_identity(owner)
        delivery_email, email_key = _validate_candidate(owner, new_email)
        return _create_recovery(
            request,
            owner,
            delivery_email,
            email_key,
            mode=LoginEmailChangeRequest.STAFF_ASSISTED,
            actor=actor,
        )


def review_login_email_recovery(request, recovery_id, *, approve, client_ip):
    """Approve or reject an assisted recovery; approval issues a new-address code."""
    if not isinstance(approve, bool):
        raise ValidationError("An explicit approval decision is required.")
    _scope_context(request)
    with transaction.atomic():
        recovery = (
            LoginEmailChangeRequest.objects.select_for_update()
            .select_related("ownership__user")
            .filter(pk=recovery_id)
            .first()
        )
        if (
            recovery is None
            or recovery.status != LoginEmailChangeRequest.PENDING_REVIEW
        ):
            raise PermissionDenied("The recovery request is not available for review.")
        reviewer = _authorize_reviewer(request, recovery)
        if recovery.expires_at <= timezone.now() or not _recovery_actors_present(
            recovery
        ):
            _expire_recovery(recovery)
            recovery.reviewed_by = reviewer
            recovery.reviewed_at = timezone.now()
            recovery.save(update_fields=["reviewed_by", "reviewed_at"])
            _recovery_event(
                request,
                recovery,
                AuditEvent.LOGIN_ADDRESS_RECOVERY_REVIEWED,
                before={"status": LoginEmailChangeRequest.PENDING_REVIEW},
                after={
                    "status": recovery.status,
                    "ownership_id": recovery.ownership_id,
                },
            )
            return None
        owner = recovery.ownership
        if not _owner_is_eligible(owner) or not constant_time_compare(
            _owner_identity_digest(owner), recovery.old_identity_digest
        ):
            recovery.status = LoginEmailChangeRequest.EXPIRED
            recovery.reviewed_by = reviewer
            recovery.reviewed_at = timezone.now()
            recovery.save(update_fields=["status", "reviewed_by", "reviewed_at"])
            _recovery_event(
                request,
                recovery,
                AuditEvent.LOGIN_ADDRESS_RECOVERY_REVIEWED,
                before={"status": LoginEmailChangeRequest.PENDING_REVIEW},
                after={
                    "status": recovery.status,
                    "ownership_id": recovery.ownership_id,
                },
            )
            return None

        before = {"status": recovery.status}
        recovery.reviewed_by = reviewer
        recovery.reviewed_at = timezone.now()
        recovery.status = (
            LoginEmailChangeRequest.PENDING_VERIFICATION
            if approve
            else LoginEmailChangeRequest.REJECTED
        )
        recovery.save(update_fields=["reviewed_by", "reviewed_at", "status"])
        _recovery_event(
            request,
            recovery,
            AuditEvent.LOGIN_ADDRESS_RECOVERY_REVIEWED,
            before=before,
            after={
                "status": recovery.status,
                "ownership_id": recovery.ownership_id,
                "reviewer_id": reviewer.pk,
            },
        )
        if not approve:
            return False
        approved_recovery_id = recovery.pk
    return _issue_recovery_code(request, approved_recovery_id, client_ip=client_ip)


def _actor_can_complete(request, recovery, owner):
    actor = _require_authenticated_actor(request)
    if not _recovery_actors_present(recovery):
        return False
    if recovery.mode == LoginEmailChangeRequest.SELF_SERVICE:
        try:
            bound_owner = _require_bound_owner(request)
        except PermissionDenied:
            return False
        return (
            bound_owner.pk == owner.pk
            and recovery.requested_by_id == actor.pk
            and recovery.reviewed_by_id is None
        )
    if recovery.mode == LoginEmailChangeRequest.STAFF_ASSISTED:
        if recovery.reviewed_by_id != actor.pk:
            return False
        try:
            return _authorize_reviewer(request, recovery).pk == actor.pk
        except PermissionDenied:
            return False
    return False


def verify_login_email_recovery(request, recovery_id, challenge_id, code):
    """Consume a proposed-address code and atomically replace the login identity."""
    try:
        host, organization_id, _, session_key, _ = _scope_context(request)
        challenge_id = uuid.UUID(str(challenge_id))
    except (PermissionDenied, ValueError, TypeError, AttributeError):
        return False
    if (
        not isinstance(code, str)
        or len(code) != 6
        or not code.isascii()
        or not code.isdecimal()
    ):
        code = ""
    now = timezone.now()
    LoginEmailChangeRequest.objects.filter(
        pk=recovery_id,
        status__in=(
            LoginEmailChangeRequest.PENDING_REVIEW,
            LoginEmailChangeRequest.PENDING_VERIFICATION,
        ),
    ).filter(
        Q(expires_at__lte=now)
        | Q(requested_by__isnull=True)
        | Q(
            mode=LoginEmailChangeRequest.STAFF_ASSISTED,
            status=LoginEmailChangeRequest.PENDING_VERIFICATION,
            reviewed_by__isnull=True,
        )
    ).update(
        status=LoginEmailChangeRequest.EXPIRED
    )
    eligible = LoginEmailRecoveryChallenge.objects.filter(
        pk=challenge_id,
        recovery_id=recovery_id,
        host=host,
        organization_id_snapshot=organization_id,
        session_digest=_digest("session", session_key),
        expires_at__gt=now,
        consumed_at__isnull=True,
        recovery__status=LoginEmailChangeRequest.PENDING_VERIFICATION,
        recovery__expires_at__gt=now,
    )
    if (
        eligible.filter(attempts__lt=MAX_ATTEMPTS).update(attempts=F("attempts") + 1)
        != 1
    ):
        return False

    with transaction.atomic():
        challenge = (
            eligible.select_for_update()
            .select_related("recovery__ownership__user")
            .first()
        )
        if challenge is None:
            return False
        recovery = challenge.recovery
        if not constant_time_compare(
            challenge.code_digest, _digest("code", f"{challenge_id}:{code}")
        ):
            return False
        if not constant_time_compare(
            challenge.identity_digest, _recovery_identity_digest(recovery)
        ):
            return False
        owner = (
            AccountOwnership.objects.select_for_update()
            .select_related("user")
            .filter(pk=recovery.ownership_id)
            .first()
        )
        if (
            owner is None
            or not _recovery_actors_present(recovery)
            or recovery.expires_at <= timezone.now()
            or not _owner_is_eligible(owner)
            or not constant_time_compare(
                _owner_identity_digest(owner), recovery.old_identity_digest
            )
        ):
            recovery.status = LoginEmailChangeRequest.EXPIRED
            recovery.save(update_fields=["status"])
            challenge.consumed_at = timezone.now()
            challenge.save(update_fields=["consumed_at"])
            return False
        if not _actor_can_complete(request, recovery, owner):
            return False
        try:
            _validate_current_login_identity(owner)
            _validate_candidate(owner, recovery.new_email)
        except ValidationError:
            recovery.status = LoginEmailChangeRequest.REJECTED
            recovery.save(update_fields=["status"])
            challenge.consumed_at = timezone.now()
            challenge.save(update_fields=["consumed_at"])
            return False

        old_email = owner.login_email
        challenge.consumed_at = timezone.now()
        challenge.save(update_fields=["consumed_at"])
        try:
            with transaction.atomic():
                owner.login_email = recovery.new_email
                owner.login_email_key = recovery.new_email_key
                owner.login_email_verified_at = timezone.now()
                owner.save(
                    update_fields=[
                        "login_email",
                        "login_email_key",
                        "login_email_verified_at",
                    ]
                )
        except IntegrityError:
            recovery.status = LoginEmailChangeRequest.REJECTED
            recovery.save(update_fields=["status"])
            return False

        recovery.status = LoginEmailChangeRequest.COMPLETED
        recovery.completed_at = timezone.now()
        recovery.save(update_fields=["status", "completed_at"])
        audit = log_event(
            event=AuditEvent.LOGIN_ADDRESS_REPLACED,
            resource=owner,
            request=request,
            organization=owner.organization,
            before={"login_email_verified": True},
            after={"login_email_verified": True, "recovery_mode": recovery.mode},
        )
        if audit is None:
            raise RuntimeError("Login-address replacement audit logging failed.")
        LoginAddressAuditDetail.objects.create(
            audit_log=audit,
            old_address=old_email,
            new_address=owner.login_email,
        )
        return True


def deliver_login_email_recovery_code(request, issued):
    """Deliver a pending recovery code without sending inside a transaction."""
    if connection.in_atomic_block or not connection.get_autocommit():
        raise TransactionManagementError(
            "Login-email recovery delivery requires database autocommit."
        )
    try:
        host, organization_id, _, session_key, _ = _scope_context(request)
    except PermissionDenied:
        return None
    challenge = (
        LoginEmailRecoveryChallenge.objects.select_related("recovery__ownership__user")
        .filter(
            pk=getattr(issued, "challenge_id", None),
            recovery_id=getattr(issued, "recovery_id", None),
            host=host,
            organization_id_snapshot=organization_id,
            session_digest=_digest("session", session_key),
            expires_at__gt=timezone.now(),
            consumed_at__isnull=True,
            recovery__status=LoginEmailChangeRequest.PENDING_VERIFICATION,
            recovery__expires_at__gt=timezone.now(),
        )
        .first()
    )
    if (
        challenge is None
        or not constant_time_compare(
            challenge.identity_digest, _recovery_identity_digest(challenge.recovery)
        )
        or not isinstance(getattr(issued, "code", None), str)
        or not constant_time_compare(
            challenge.code_digest,
            _digest("code", f"{challenge.pk}:{issued.code}"),
        )
    ):
        return None
    try:
        if not _actor_can_complete(
            request, challenge.recovery, challenge.recovery.ownership
        ):
            return None
    except PermissionDenied:
        return None
    try:
        sent = send_otp_email(
            challenge.recovery.new_email,
            issued.code,
            organization=challenge.recovery.ownership.organization,
            expires_in=f"{int(CHALLENGE_TTL.total_seconds() // 60)} minutes",
        )
        if sent != 1:
            raise RecoveryCodeDeliveryError("Recovery-code delivery was not confirmed.")
    except Exception as exc:
        LoginEmailRecoveryChallenge.objects.filter(
            pk=challenge.pk, consumed_at__isnull=True
        ).update(consumed_at=timezone.now())
        logger.error(
            "Login-email recovery-code delivery failed (error=%s).",
            type(exc).__name__,
        )
        raise RecoveryCodeDeliveryError("Recovery-code delivery failed.") from None
    return challenge.pk
