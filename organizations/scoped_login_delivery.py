"""Synchronous scoped login-code delivery."""

import logging

from django.conf import settings
from django.db import connection
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from organizations.login_challenge import CHALLENGE_TTL, issue_challenge
from organizations.login_identity import normalize_login_email
from organizations.models import ScopedLoginChallenge
from organizations.profile_bootstrap import (
    PROFILE_SESSION_KEY,
    prepare_profile_challenge,
)
from programs.utils.notifications import send_otp_email

logger = logging.getLogger(__name__)

BACKEND_CATEGORIES = {
    "django.core.mail.backends.console.EmailBackend": "console",
    "django.core.mail.backends.dummy.EmailBackend": "dummy",
    "django.core.mail.backends.locmem.EmailBackend": "locmem",
    "django.core.mail.backends.filebased.EmailBackend": "file",
    "django.core.mail.backends.smtp.EmailBackend": "smtp",
    "GoSAdminPortal.mail_backends.RedirectEmailBackend": "redirect",
    "GoSAdminPortal.mail_backends.ToSendEmailBackend": "tosend",
}


class LoginCodeDeliveryError(Exception):
    """A login-code delivery attempt failed or had an ambiguous outcome."""


def request_scoped_login_code(request, email, *, client_ip):
    """Issue a challenge and deliver it if the account exists."""
    if connection.in_atomic_block or not connection.get_autocommit():
        logger.error("Scoped login code request requires database autocommit.")
        raise TransactionManagementError(
            "Scoped login code requests require database autocommit."
        )
    request.session.pop(PROFILE_SESSION_KEY, None)
    issued = issue_challenge(request, email, client_ip=client_ip)
    recipient = issued.recipient
    if recipient is None:
        recipient = prepare_profile_challenge(
            request, normalize_login_email(email), issued.challenge_id
        )
    if recipient is None:
        trace_id = getattr(request, "_scoped_login_trace_id", None)
        if trace_id:
            logger.info(
                "scoped_login outcome=no_eligible_recipient trace_id=%s", trace_id
            )
        return issued.challenge_id
    trace_id = getattr(request, "_scoped_login_trace_id", None)
    if trace_id:
        configured_backend = settings.MAILERS.get("default", {}).get("BACKEND", "")
        backend = BACKEND_CATEGORIES.get(configured_backend, "other")
        logger.info(
            "scoped_login outcome=delivery_started trace_id=%s backend=%s",
            trace_id,
            backend,
        )
    try:
        sent = send_otp_email(
            recipient,
            issued.code,
            organization=request.organization,
            expires_in=f"{int(CHALLENGE_TTL.total_seconds() // 60)} minutes",
        )
        if sent != 1:
            raise LoginCodeDeliveryError("Login code delivery was not confirmed.")
    except Exception as exc:
        request.session.pop(PROFILE_SESSION_KEY, None)
        ScopedLoginChallenge.objects.filter(
            pk=issued.challenge_id, consumed_at__isnull=True
        ).update(consumed_at=timezone.now())
        logger.error(
            "Login code delivery failed (error=%s, trace_id=%s).",
            type(exc).__name__,
            getattr(request, "_scoped_login_trace_id", "unavailable"),
        )
        raise LoginCodeDeliveryError("Login code delivery failed.") from None
    if trace_id:
        logger.info(
            "scoped_login outcome=backend_accepted trace_id=%s backend=%s",
            trace_id,
            backend,
        )
    return issued.challenge_id
