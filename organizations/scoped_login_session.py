"""Staged code-to-session completion; not connected to any route."""

from django.contrib.auth import SESSION_KEY, login, logout
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from audit.events import AuditEvent
from audit.models import LoginAddressAuditDetail
from audit.service import log_event
from organizations.login_challenge import _verify_challenge
from organizations.models import AccountOwnership
from organizations.scoped_auth_session import bind_authenticated_session


def _record_initial_login_email_verification(request, verified):
    ownership_id, login_email, login_email_key = verified.identity
    with transaction.atomic():
        ownership = (
            AccountOwnership.objects.select_for_update().filter(pk=ownership_id).first()
        )
        if (
            ownership is None
            or ownership.login_email != login_email
            or ownership.login_email_key != login_email_key
        ):
            raise PermissionDenied("Login identity changed during authentication.")
        if ownership.login_email_verified_at is not None:
            return

        ownership.login_email_verified_at = timezone.now()
        ownership.save(update_fields=["login_email_verified_at"])
        audit = log_event(
            event=AuditEvent.LOGIN_ADDRESS_VERIFIED,
            resource=ownership,
            request=request,
            organization=ownership.organization,
            before={"login_email_verified": False},
            after={"login_email_verified": True},
            notes="Verified during the account's first scoped login.",
        )
        if audit is None:
            raise RuntimeError("Login identity audit logging failed.")
        LoginAddressAuditDetail.objects.create(
            audit_log=audit,
            old_address=None,
            new_address=ownership.login_email,
        )


def complete_scoped_login(request, challenge_id, code):
    """Consume a code, then create and bind a Django session."""
    if request.user.is_authenticated or SESSION_KEY in request.session:
        raise PermissionDenied("An authenticated session cannot be replaced here.")
    verified = _verify_challenge(request, challenge_id, code)
    if verified is None:
        return False
    _record_initial_login_email_verification(request, verified)
    login(request, verified.user, backend="django.contrib.auth.backends.ModelBackend")
    try:
        bind_authenticated_session(request, expected_identity=verified.identity)
    except PermissionDenied:
        logout(request)
        raise
    return True
