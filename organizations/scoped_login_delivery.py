"""Staged, synchronous scoped login-code delivery."""

import logging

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
        return issued.challenge_id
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
        logger.error("Login code delivery failed (error=%s).", type(exc).__name__)
        raise LoginCodeDeliveryError("Login code delivery failed.") from None
    return issued.challenge_id
