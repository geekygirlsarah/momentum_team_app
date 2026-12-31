"""Prepare explicitly reviewed platform and tenant accounts for scoped login."""

import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction

from audit.events import AuditEvent
from audit.service import log_event
from organizations.login_email_policy import login_email_policy_error_message
from organizations.login_email_recovery import _require_bound_owner
from organizations.login_identity import normalize_login_email
from organizations.models import (
    AccountOwnership,
    Organization,
    ScopedLoginAddress,
    UserOrganizationMembership,
)
from organizations.scoped_auth_session import _scope, _session_user_matches
from programs.models import Adult, Student


def _platform_actor(request):
    scope = _scope(request)
    if (
        scope is None
        or not scope[2]
        or not _session_user_matches(request, require_key=True)
    ):
        raise PermissionDenied("An authenticated platform session is required.")
    actor = (
        get_user_model()
        .objects.select_for_update()
        .filter(pk=request.user.pk, is_active=True, is_superuser=True)
        .first()
    )
    if actor is None:
        raise PermissionDenied("An active platform superuser is required.")
    if getattr(settings, "SCOPED_AUTH_ROUTES_ENABLED", False):
        owner = _require_bound_owner(request)
        if owner.organization_id is not None:
            raise PermissionDenied("A bound platform account is required.")
    return actor


def _check_address(organization, email, roles=()):
    normalized_login_email = normalize_login_email(email)
    if organization is not None:
        problem = login_email_policy_error_message(organization, roles, email)
        if problem:
            raise ValidationError(problem)
    if (
        AccountOwnership.objects.filter(
            organization=organization, login_email_key=normalized_login_email
        ).exists()
        or ScopedLoginAddress.objects.filter(
            organization=organization, email_key=normalized_login_email
        ).exists()
    ):
        raise ValidationError("The initial login address is unavailable in this scope.")
    return normalized_login_email


def _create_ownership(user, organization, email, normalized_login_email):
    try:
        with transaction.atomic():
            return AccountOwnership.objects.create(
                user=user,
                organization=organization,
                login_email=email.strip(),
                login_email_key=normalized_login_email,
            )
    except IntegrityError as exc:
        raise ValidationError(
            "The account or initial login address is unavailable in this scope."
        ) from exc


@transaction.atomic
def prepare_platform_account(request, login_email):
    """Create a separate platform user whose login address still needs proof."""
    actor = _platform_actor(request)
    normalized_login_email = _check_address(None, login_email)
    user = get_user_model().objects.create_superuser(
        username=f"platform-{uuid.uuid4().hex}", email="", password=None
    )
    _create_ownership(user, None, login_email, normalized_login_email)
    audit = log_event(
        request=request,
        event=AuditEvent.ACCOUNT_CREATED,
        resource=user,
        actor=actor,
        after={
            "user_id": user.pk,
            "platform_account": True,
            "login_email_pending_verification": True,
        },
        notes="Prepared a separate platform account for scoped authentication.",
    )
    if audit is None:
        raise RuntimeError("Account creation audit logging failed.")
    return user


@transaction.atomic
def convert_superuser_to_tenant(
    request, user_id, organization_id, login_email, *, confirm_quiescent
):
    """Preserve team references while converting a combined account at cutover."""
    if not getattr(settings, "SCOPED_AUTH_ROUTES_ENABLED", False):
        raise PermissionDenied("Scoped authentication must already be enabled.")
    actor = _platform_actor(request)
    if not confirm_quiescent:
        raise ValidationError("Stop account and membership writers before conversion.")

    user = get_user_model().objects.select_for_update().filter(pk=user_id).first()
    if user is not None and actor.pk == user.pk:
        raise PermissionDenied("A separate platform account must perform conversion.")
    organization = (
        Organization.objects.select_for_update()
        .filter(pk=organization_id, is_active=True)
        .first()
    )
    if user is None or not user.is_active or not user.is_superuser:
        raise ValidationError("Select an active combined superuser account.")
    if organization is None:
        raise ValidationError("Select an active organization.")
    if AccountOwnership.objects.filter(user=user).exists():
        raise ValidationError("The selected account already has an owner.")
    memberships = UserOrganizationMembership.objects.filter(user=user)
    if set(memberships.values_list("organization_id", flat=True)) != {organization.pk}:
        raise ValidationError(
            "Memberships must belong only to the selected organization."
        )
    if not memberships.filter(
        organization=organization, role="LeadMentor", is_active=True
    ).exists():
        raise ValidationError("An active Lead Mentor membership is required.")
    if any(
        model.all_objects.filter(user=user).exclude(organization=organization).exists()
        for model in (Adult, Student)
    ):
        raise ValidationError("The account has a profile in another organization.")
    if (
        user.user_permissions.exists()
        or user.groups.exclude(
            name__in=["LeadMentor", "Mentor", "Parent", "Student", "Alumni"]
        ).exists()
    ):
        raise ValidationError(
            "Review direct permissions and non-role groups before conversion."
        )
    lead_group = Group.objects.filter(name="LeadMentor").first()
    if lead_group is None:
        raise ValidationError("The Lead Mentor permission group is missing.")
    tenant_roles = memberships.filter(
        organization=organization, is_active=True
    ).values_list("role", flat=True)
    normalized_login_email = _check_address(organization, login_email, tenant_roles)
    ownership = _create_ownership(
        user, organization, login_email, normalized_login_email
    )
    was_staff = user.is_staff
    added_lead_group = not user.groups.filter(pk=lead_group.pk).exists()
    user.groups.add(lead_group)
    user.is_superuser = False
    user.is_staff = False
    user.save(update_fields=["is_superuser", "is_staff"])
    audit = log_event(
        request=request,
        event=AuditEvent.ROLE_CHANGED,
        resource=ownership,
        actor=actor,
        organization=organization,
        before={"is_superuser": True, "is_staff": was_staff},
        after={
            "is_superuser": False,
            "is_staff": False,
            "user_id": user.pk,
            "organization_id": organization.pk,
            "ownership_id": ownership.pk,
            "lead_mentor_group_added": added_lead_group,
            "login_email_pending_verification": True,
        },
        notes="Converted a combined account to its existing tenant identity.",
    )
    if audit is None:
        raise RuntimeError("Account conversion audit logging failed.")
    return ownership
