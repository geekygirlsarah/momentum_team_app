"""Create a tenant account only after an unambiguous profile email is verified."""

import json
import logging
import secrets
import uuid

from django.contrib.auth import SESSION_KEY, get_user_model, login, logout
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from audit.events import AuditEvent
from audit.models import AuditLog, LoginAddressAuditDetail
from audit.service import log_event
from organizations.login_challenge import MAX_ATTEMPTS, _digest, _scope
from organizations.login_identity import normalize_login_email
from organizations.models import (
    AccountOwnership,
    Organization,
    ScopedLoginAddress,
    ScopedLoginChallenge,
    UserOrganizationMembership,
)
from organizations.scoped_auth_session import bind_authenticated_session
from programs.models import Adult, Student
from programs.signals import (
    ensure_group,
    sync_adult_memberships,
    sync_student_memberships,
)
from programs.utils.email_coordination import lock_first_login_profiles

PROFILE_SESSION_KEY = "scoped_first_login_profile"
PROFILE_MODELS = {"adult": Adult, "student": Student}
logger = logging.getLogger(__name__)


class ProfileIdentityConflict(Exception):
    """A competing scoped identity was claimed during verification."""


def _snapshot(profile, label, field):
    values = [
        label,
        profile.pk,
        profile.organization_id,
        profile.profile_revision,
        profile.user_id,
        profile.is_incomplete_application_profile,
        profile.personal_email,
        profile.org_email,
        field,
    ]
    if label == "adult":
        values.extend(
            [
                profile.is_parent,
                profile.is_mentor,
                profile.is_alumni,
                profile.login_enabled,
                profile.mentor_active,
            ]
        )
    else:
        values.append(profile.graduated)
    return salted_hmac(
        "organizations.profile_bootstrap.snapshot",
        json.dumps(values, separators=(",", ":"), ensure_ascii=True),
        algorithm="sha256",
    ).hexdigest()


def _matching_profile(organization, email):
    """Include linked and incomplete profiles when detecting ambiguity."""
    matches = []
    for label, model in PROFILE_MODELS.items():
        rows = (
            model.all_objects.filter(organization_id=organization.pk)
            .order_by()
            .values_list("pk", "personal_email", "org_email")
            .iterator()
        )
        for pk, personal, institutional in rows:
            fields = [
                field
                for field, value in (
                    ("personal_email", personal),
                    ("org_email", institutional),
                )
                if value and value.strip().casefold() == email
            ]
            if fields:
                matches.append((label, pk, fields[0]))
                if len(matches) > 1:
                    return None
    if len(matches) != 1:
        return None
    label, pk, field = matches[0]
    profile = (
        PROFILE_MODELS[label]
        .all_objects.filter(pk=pk, organization_id=organization.pk)
        .first()
    )
    return (label, profile, field) if profile else None


def _eligible(organization, label, profile, field, email):
    if (
        not organization.is_active
        or profile.organization_id != organization.pk
        or profile.user_id is not None
        or profile.is_incomplete_application_profile
        or not getattr(profile, field)
    ):
        return False
    try:
        if normalize_login_email(getattr(profile, field)) != email:
            return False
    except ValidationError:
        return False
    if label == "student":
        roles = [] if profile.graduated else ["student"]
    else:
        roles = []
        if profile.is_parent:
            roles.append("parent")
        if profile.is_alumni:
            roles.append("alumni")
        if profile.is_mentor and profile.mentor_active:
            roles.append("mentor")
        if not profile.login_enabled:
            return False
    return bool(roles) and (
        not any(organization.is_role_forced_org_email(role) for role in roles)
        or organization.is_org_email(email)
    )


def prepare_profile_challenge(request, email, challenge_id):
    """Attach an eligible profile snapshot to an otherwise unknown challenge."""
    request.session.pop(PROFILE_SESSION_KEY, None)
    organization = getattr(request, "organization", None)
    if organization is None:
        return None
    if (
        AccountOwnership.objects.filter(
            organization=organization, login_email_key=email
        ).exists()
        or ScopedLoginAddress.objects.filter(
            organization=organization, email_key=email
        ).exists()
    ):
        return None
    match = _matching_profile(organization, email)
    if match is None:
        return None
    label, profile, field = match
    if not _eligible(organization, label, profile, field, email):
        return None
    snapshot = _snapshot(profile, label, field)
    if (
        ScopedLoginChallenge.objects.filter(
            pk=challenge_id, ownership__isnull=True, consumed_at__isnull=True
        ).update(identity_digest=snapshot)
        != 1
    ):
        raise RuntimeError("Unable to prepare first-login challenge.")
    request.session[PROFILE_SESSION_KEY] = [str(challenge_id), label, profile.pk, field]
    return getattr(profile, field).strip()


def complete_profile_login(request, challenge_id, code):
    """Verify a bound challenge and atomically create and bind a new account."""
    if request.user.is_authenticated or SESSION_KEY in request.session:
        raise PermissionDenied("Sign out before starting a new login.")
    try:
        host, organization_id, _, session_key = _scope(request)
        challenge_id = uuid.UUID(str(challenge_id))
        descriptor = request.session[PROFILE_SESSION_KEY]
        saved_id, label, pk, field = descriptor
        if (
            organization_id is None
            or str(challenge_id) != saved_id
            or label not in PROFILE_MODELS
            or field not in ("personal_email", "org_email")
            or not isinstance(pk, int)
        ):
            return False
    except (PermissionDenied, ValueError, TypeError, KeyError, AttributeError):
        return False
    if (
        not isinstance(code, str)
        or len(code) != 6
        or not code.isascii()
        or not code.isdecimal()
    ):
        code = ""
    try:
        with transaction.atomic():
            lock_first_login_profiles(organization_id)
            organization = (
                Organization.objects.select_for_update()
                .filter(pk=organization_id)
                .first()
            )
            if organization is None or not organization.is_active:
                return False
            eligible = ScopedLoginChallenge.objects.filter(
                pk=challenge_id,
                ownership__isnull=True,
                organization_id_snapshot=organization_id,
                host=host,
                session_digest=_digest("session", session_key),
                expires_at__gt=timezone.now(),
                consumed_at__isnull=True,
                attempts__lt=MAX_ATTEMPTS,
            )
            if eligible.update(attempts=F("attempts") + 1) != 1:
                return False
            challenge = ScopedLoginChallenge.objects.get(pk=challenge_id)
            if not constant_time_compare(
                challenge.code_digest, _digest("code", f"{challenge_id}:{code}")
            ):
                return False
            profile = (
                PROFILE_MODELS[label]
                .all_objects.select_for_update()
                .filter(pk=pk, organization_id=organization_id)
                .first()
            )
            if profile is None or not constant_time_compare(
                challenge.identity_digest, _snapshot(profile, label, field)
            ):
                return False
            try:
                email = normalize_login_email(getattr(profile, field))
            except ValidationError:
                return False
            match = _matching_profile(organization, email)
            if (
                match is None
                or match[0] != label
                or match[1].pk != profile.pk
                or not _eligible(organization, label, profile, field, email)
                or AccountOwnership.objects.filter(
                    organization=organization, login_email_key=email
                ).exists()
                or ScopedLoginAddress.objects.filter(
                    organization=organization, email_key=email
                ).exists()
            ):
                return False
            if (
                ScopedLoginChallenge.objects.filter(
                    pk=challenge_id,
                    consumed_at__isnull=True,
                    expires_at__gt=timezone.now(),
                    attempts__lte=MAX_ATTEMPTS,
                ).update(consumed_at=timezone.now())
                != 1
            ):
                return False
            user = get_user_model().objects.create_user(
                username="tenant-" + secrets.token_hex(16), email=""
            )
            try:
                with transaction.atomic():
                    owner = AccountOwnership.objects.create(
                        user=user,
                        organization=organization,
                        login_email=getattr(profile, field).strip(),
                        login_email_key=email,
                        login_email_verified_at=timezone.now(),
                    )
            except IntegrityError:
                if (
                    AccountOwnership.objects.filter(
                        organization=organization, login_email_key=email
                    ).exists()
                    or ScopedLoginAddress.objects.filter(
                        organization=organization, email_key=email
                    ).exists()
                ):
                    raise ProfileIdentityConflict from None
                raise
            link_audits = AuditLog.objects.filter(
                event=AuditEvent.PROFILE_LINK_CHANGED,
                resource_type=profile._meta.object_name,
                resource_id=str(profile.pk),
            )
            previous_audit_id = (
                link_audits.order_by("-pk").values_list("pk", flat=True).first() or 0
            )
            profile.user = user
            profile.save(update_fields=["user"])
            if label == "adult":
                sync_adult_memberships(profile)
            else:
                sync_student_memberships(profile)
            memberships = list(
                UserOrganizationMembership.objects.filter(
                    user=user, organization=organization
                )
            )
            active_roles = {
                membership.role for membership in memberships if membership.is_active
            }
            if not active_roles:
                raise PermissionDenied("Profile has no active local role.")
            for role in ("Student", "Parent", "Mentor"):
                if role in active_roles:
                    user.groups.add(ensure_group(role))
                else:
                    user.groups.remove(*user.groups.filter(name=role))
            for event, resource in [
                (AuditEvent.ACCOUNT_CREATED, user),
                *((AuditEvent.ROLE_CHANGED, membership) for membership in memberships),
            ]:
                if (
                    log_event(
                        event=event,
                        resource=resource,
                        request=request,
                        organization=organization,
                        notes="Created a verified tenant account from a role profile.",
                    )
                    is None
                ):
                    raise RuntimeError("First-login audit logging failed.")
            if not link_audits.filter(
                pk__gt=previous_audit_id, after__user_id=user.pk
            ).exists() and (
                log_event(
                    event=AuditEvent.PROFILE_LINK_CHANGED,
                    resource=profile,
                    request=request,
                    organization=organization,
                    before={"user_id": None},
                    after={"user_id": user.pk},
                    notes="Linked during verified profile first login.",
                )
                is None
            ):
                raise RuntimeError("First-login audit logging failed.")
            audit = log_event(
                event=AuditEvent.LOGIN_ADDRESS_VERIFIED,
                resource=owner,
                request=request,
                organization=organization,
                after={"login_email_verified": True},
                notes="Verified during profile first login.",
            )
            if audit is None:
                raise RuntimeError("First-login audit logging failed.")
            LoginAddressAuditDetail.objects.create(
                audit_log=audit, old_address=None, new_address=owner.login_email
            )
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            try:
                bind_authenticated_session(
                    request, expected_identity=(owner.pk, owner.login_email, email)
                )
            except PermissionDenied:
                logout(request)
                raise
        return True
    except ProfileIdentityConflict:
        logger.warning("First-login identity conflicted with an existing claim.")
        return False
