"""
Thin service layer for writing AuditLog entries.

Usage
-----
    from audit.service import log_event
    from audit.events import AuditEvent

    log_event(
        request=request,
        event=AuditEvent.ROLE_CHANGED,
        resource=some_user_instance,
        before={"role": "staff"},
        after={"role": "admin"},
    )
"""

from __future__ import annotations

import logging

from momentum.client_ip import get_client_ip

from .events import AuditEvent
from .models import AuditLog

logger = logging.getLogger("audit")

SENSITIVE_AUDIT_EXACT_KEYS = {
    "password",
    "password_hash",
    "raw_password",
    "user_password",
    "passwords",
    "secret",
    "secret_key",
    "token",
    "otp",
    "auth_token",
    "access_token",
    "api_key",
    "fernet_key",
    "file_encryption_key",
    "encryption_key",
    "allergies",
    "dietary_restrictions",
    "medical_notes",
    "ssn",
    "tax_return",
}


def _is_sensitive_key(field_name: str) -> bool:
    key_lower = str(field_name).lower()
    if key_lower in SENSITIVE_AUDIT_EXACT_KEYS:
        return True
    for part in ("password", "secret", "token", "otp", "api_key"):
        if part in key_lower:
            return True
    return False


def sanitize_audit_payload(payload):
    """Recursively redact sensitive keys in audit dictionary/list structures."""
    if isinstance(payload, dict):
        sanitized = {}
        for k, v in payload.items():
            if _is_sensitive_key(k):
                sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = sanitize_audit_payload(v)
        return sanitized
    if isinstance(payload, list):
        return [sanitize_audit_payload(item) for item in payload]
    if isinstance(payload, tuple):
        return tuple(sanitize_audit_payload(item) for item in payload)
    return payload


def _get_ip(request) -> str | None:
    if not request:
        return None
    return get_client_ip(request)


def _get_session_id(request) -> str:
    if not request:
        return ""
    try:
        return request.session.session_key or ""
    except AttributeError:
        return ""


def _request_organization_id(request, resource, organization=None):
    """Attribute only tenant requests that agree with the resource's ownership."""
    request_organization = getattr(request, "organization", None)
    if request is not None and (
        request_organization is None
        or getattr(request, "_is_platform_domain", False)
        or (organization is not None and organization.pk != request_organization.pk)
    ):
        return None
    organization = organization or request_organization
    if organization is None:
        return None
    if (
        hasattr(resource, "organization_id")
        and resource.organization_id != organization.pk
    ):
        return None
    label = getattr(getattr(resource, "_meta", None), "label_lower", None)
    if label == "organizations.organization":
        if resource.pk != organization.pk:
            return None
    if label == "programs.adultstudentrelationship" and (
        resource.adult.organization_id != organization.pk
        or resource.student.organization_id != organization.pk
    ):
        return None
    from django.contrib.auth import get_user_model

    if isinstance(resource, get_user_model()):
        from organizations.models import UserOrganizationMembership

        if not UserOrganizationMembership.objects.filter(
            user_id=resource.pk, organization_id=organization.pk
        ).exists():
            return None
    return organization.pk


def log_event(
    *,
    event: AuditEvent,
    resource,
    request=None,
    actor=None,
    organization=None,
    before: dict | None = None,
    after: dict | None = None,
    outcome: str = AuditLog.SUCCESS,
    notes: str = "",
) -> AuditLog | None:
    """
    Write one immutable AuditLog record and mirror it to the Python logger.

    Parameters
    ----------
    event:    One of the AuditEvent choices.
    resource: The Django model instance being acted on.
    request:  The current HttpRequest (resolves IP, session, and actor).
              Pass None for management commands or background tasks.
    actor:    Explicit actor override (defaults to request.user when omitted).
    organization: Explicit authoritative organization, when known by the caller.
              A supplied request must resolve to the same organization.
    before:   Dict of field values before the change.
    after:    Dict of field values after the change.
    outcome:  AuditLog.SUCCESS (default) or AuditLog.FAILURE.
    notes:    Optional freeform context string.

    Returns
    -------
    The saved AuditLog instance, or None if an internal error occurred.
    Audit failures are deliberately swallowed so they never crash the
    primary operation.
    """
    try:
        resolved_actor = actor
        if resolved_actor is None and request is not None:
            user = getattr(request, "user", None)
            if user is not None and user.is_authenticated:
                resolved_actor = user

        entry = AuditLog(
            organization_id=_request_organization_id(request, resource, organization),
            actor=resolved_actor,
            event=event,
            resource_type=type(resource).__name__,
            resource_id=str(resource.pk),
            resource_repr=str(resource),
            before=sanitize_audit_payload(before),
            after=sanitize_audit_payload(after),
            ip_address=_get_ip(request),
            session_id=_get_session_id(request),
            outcome=outcome,
            notes=notes,
        )
        entry.save()
        return entry

    except Exception as e:
        # Avoid logging exception messages/tracebacks that may include sensitive data.
        # Keep the log informative by including the event and the exception type only.
        # Log a sanitized, constant-form event label to satisfy CodeQL/GHAS.
        safe_event = getattr(event, "name", str(event))
        logger.error(
            "Failed to write audit log entry for event=%s (error=%s)",
            safe_event,
            type(e).__name__,
        )
        return None


def log_deletion(
    *,
    resource,
    request=None,
    actor=None,
    before: dict | None = None,
    notes: str = "",
) -> AuditLog | None:
    """
    Write an immutable RECORD_DELETED audit entry for a record about to be removed.

    Call this immediately BEFORE ``obj.delete()`` (or in ``form_valid`` ahead of
    ``super().form_valid(form)`` for generic ``DeleteView`` subclasses) so the
    snapshot in ``before`` still describes a live row. Failures are swallowed the
    same way as :func:`log_event`.
    """
    return log_event(
        event=AuditEvent.RECORD_DELETED,
        resource=resource,
        request=request,
        actor=actor,
        before=before,
        notes=notes or f"{type(resource).__name__} deleted",
    )
