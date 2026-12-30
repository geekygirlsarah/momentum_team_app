"""Shared, database-backed limits for issuing login challenges."""

from datetime import datetime
from datetime import timezone as datetime_timezone

from django.core.exceptions import ValidationError
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import salted_hmac

from organizations.login_client_ip import normalize_ip_address
from organizations.login_identity import normalize_login_email
from organizations.models import LoginIssueRateLimit

EMAIL_LIMIT = 5
EMAIL_WINDOW_SECONDS = 3600
IP_LIMIT = 20
IP_WINDOW_SECONDS = 60


class LoginRateLimitExceeded(Exception):
    """A challenge cannot currently be issued."""

    def __init__(self, *args, ip_limited=False, email_limited=False):
        super().__init__(*args)
        self.ip_limited = ip_limited
        self.email_limited = email_limited


def _consume(scope, value, limit, window_seconds, now):
    start = int(now.timestamp()) // window_seconds * window_seconds
    digest = salted_hmac(
        "organizations.login_issue_limit." + scope, value, algorithm="sha256"
    ).hexdigest()
    bucket, _ = LoginIssueRateLimit.objects.get_or_create(
        key_digest=digest,
        window_start=start,
        defaults={
            "expires_at": datetime.fromtimestamp(
                start + window_seconds, tz=datetime_timezone.utc
            )
        },
    )
    return (
        LoginIssueRateLimit.objects.filter(pk=bucket.pk, count__lt=limit).update(
            count=F("count") + 1
        )
        == 1
    )


def consume_login_issue_limits(email, client_ip):
    """Reserve limits and return the normalized email, using a trusted client IP."""
    try:
        address = str(normalize_ip_address(client_ip))
    except ValueError as exc:
        raise ValueError("A valid trusted client IP is required.") from exc

    now = timezone.now()
    ip_allowed = _consume("ip", address, IP_LIMIT, IP_WINDOW_SECONDS, now)
    try:
        email = normalize_login_email(email)
    except ValidationError:
        if not ip_allowed:
            raise LoginRateLimitExceeded(
                "Login-code request limit exceeded.", ip_limited=True
            ) from None
        raise
    email_allowed = _consume("email", email, EMAIL_LIMIT, EMAIL_WINDOW_SECONDS, now)
    if not ip_allowed or not email_allowed:
        raise LoginRateLimitExceeded(
            "Login-code request limit exceeded.",
            ip_limited=not ip_allowed,
            email_limited=not email_allowed,
        )
    return email
