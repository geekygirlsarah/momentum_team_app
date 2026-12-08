"""Staged, synchronous login-code delivery; not connected to any route."""

import logging

from django.db import connection
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from organizations.login_challenge import CHALLENGE_TTL, issue_challenge
from organizations.models import ScopedLoginChallenge
from programs.utils.notifications import send_otp_email

logger = logging.getLogger(__name__)


class LoginCodeDeliveryError(Exception):
    """A login-code delivery attempt failed or had an ambiguous outcome."""


def request_scoped_login_code(request, email, *, client_ip):
    """Issue a challenge and deliver it if the account exists."""
    if connection.in_atomic_block or not connection.get_autocommit():
        logger.error("Scoped login code request requires database autocommit.")
        raise TransactionManagementError(
            "Scoped login code requests require database autocommit."
        )
    issued = issue_challenge(request, email, client_ip=client_ip)
    if issued.recipient is None:
        return issued.challenge_id
    try:
        sent = send_otp_email(
            issued.recipient,
            issued.code,
            organization=request.organization,
            expires_in=f"{int(CHALLENGE_TTL.total_seconds() // 60)} minutes",
        )
        if sent != 1:
            raise LoginCodeDeliveryError("Login code delivery was not confirmed.")
    except Exception as exc:
        ScopedLoginChallenge.objects.filter(
            pk=issued.challenge_id, consumed_at__isnull=True
        ).update(consumed_at=timezone.now())
        logger.error("Login code delivery failed (error=%s).", type(exc).__name__)
        raise LoginCodeDeliveryError("Login code delivery failed.") from None
    return issued.challenge_id
