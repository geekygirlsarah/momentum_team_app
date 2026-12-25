"""Throttling for the public application wizard (/apply/).

The wizard is exempt from the login-required middleware, so anonymous users
can hit it directly. These helpers cap how often an IP can POST to the wizard
and how often a single email/application can request or verify OTP codes,
blunting DoS, mass-application and email-harvesting abuse.

Counters live in Django's cache framework so they persist between requests
(and, when a shared cache backend is configured, across app servers). Limits
are read from settings at call time so ``override_settings`` works in tests.
"""

from __future__ import annotations

import hashlib
import logging
import math
import time

from django.conf import settings
from django.core.cache import caches
from django.db import DatabaseError
from django.shortcuts import render
from django.urls import reverse

from GoSAdminPortal.client_ip import get_client_ip
from organizations.models import Organization, OrganizationSettings

logger = logging.getLogger(__name__)


def _cache_key(scope: str, key: str) -> str:
    value = f"{scope}\0{key or 'unresolved'}".encode("utf-8")
    digest = hashlib.sha256(value).hexdigest()
    return f"gos_rate_limit:{scope}:{digest}"


def rate_limit_hit(scope: str, key: str, limit: int, window_seconds: int):
    """Record one hit against ``scope/key`` and report whether it's allowed.

    Returns ``(allowed, retry_after_seconds)``. ``allowed`` is ``False`` once
    more than ``limit`` hits land inside ``window_seconds``; in that case
    ``retry_after_seconds`` is how long until the window resets.
    """
    cache = caches["security"]
    cache_key = _cache_key(scope, key)
    start_key = f"{cache_key}:start"
    now = time.time()
    window_seconds = max(1, int(window_seconds))
    try:
        if not cache.add(start_key, now, timeout=window_seconds):
            start = cache.get(start_key)
            if start is None:
                start = now
                cache.add(start_key, start, timeout=window_seconds)
        else:
            start = now

        if cache.add(cache_key, 1, timeout=window_seconds):
            count = 1
        else:
            count = cache.incr(cache_key)
    except Exception as exc:
        logger.warning(
            "Rate-limit cache unavailable; denying request (%s).", type(exc).__name__
        )
        return False, window_seconds

    if count <= limit:
        return True, 0

    elapsed = max(0, now - float(start))
    retry_after = max(1, int(math.ceil(window_seconds - elapsed)))
    return False, retry_after


def _friendly_duration(seconds: int) -> str:
    """Turn a retry-after countdown into a friendly human phrase."""
    seconds = max(1, int(seconds))
    if seconds >= 60:
        minutes = int(round(seconds / 60))
        if minutes == 1:
            return "about a minute"
        return f"about {minutes} minutes"
    if seconds == 1:
        return "about a second"
    return f"about {seconds} seconds"


def _organization_contact_email(request) -> str:
    organization: Organization | None = getattr(request, "organization", None)
    if organization is None:
        return ""

    contact_email = organization.get_setting("contact_email", "")
    if isinstance(contact_email, str) and contact_email.strip():
        return contact_email.strip()

    try:
        data = (
            OrganizationSettings.objects.filter(organization=organization)
            .values_list("data", flat=True)
            .first()
        )
    except DatabaseError:
        return ""

    if not isinstance(data, dict):
        return ""
    contact_email = data.get("contact_email")
    if isinstance(contact_email, str) and contact_email.strip():
        return contact_email.strip()

    email_settings = data.get("email_settings")
    if not isinstance(email_settings, dict):
        return ""
    email = email_settings.get("contact_email") or email_settings.get("reply_to_email")
    return email.strip() if isinstance(email, str) else ""


def _organization_data_access_policy_url(request) -> str:
    organization = getattr(request, "organization", None)
    if organization is None:
        return ""

    try:
        from programs.models import MentorAgreement

        has_active_policy = MentorAgreement.objects.filter(
            organization=organization,
            slug="data-access-policy",
            is_active=True,
        ).exists()
    except DatabaseError:
        return ""

    if not has_active_policy:
        return ""
    return reverse("mentor_data_access_policy")


def rate_limited_response(
    request,
    retry_after: int,
    return_url: str = "/apply/",
    return_label: str = "Back to the application",
    profile_access_limit: bool = False,
):
    """Build a 429 response with a Retry-After header and a friendly page."""
    response = render(
        request,
        "429.html",
        {
            "retry_after": retry_after,
            "retry_after_text": _friendly_duration(retry_after),
            "return_url": return_url,
            "return_label": return_label,
            "rate_limit_contact_email": _organization_contact_email(request),
            "profile_access_limit": profile_access_limit,
            "data_access_policy_url": (
                _organization_data_access_policy_url(request)
                if profile_access_limit
                else ""
            ),
        },
        status=429,
    )
    response["Retry-After"] = str(retry_after)
    return response


def check_rate_limit(request, scope: str, key: str, limit: int, window_seconds: int):
    """Return a 429 response if the limit is exceeded, else ``None``.

    No-op (returns ``None``) when throttling is disabled (the test suite).
    """
    if not getattr(settings, "APPLY_RATE_LIMIT_ENABLED", True):
        return None
    allowed, retry_after = rate_limit_hit(scope, key, limit, window_seconds)
    if allowed:
        return None
    return rate_limited_response(request, retry_after)


def check_otp_send_limit(request, email: str):
    """Limit OTP code requests to ``APPLY_OTP_SEND_LIMIT`` per email / hour."""
    email = (email or "").strip().lower()
    if not email:
        return None
    return check_rate_limit(
        request,
        "otp_send",
        email,
        getattr(settings, "APPLY_OTP_SEND_LIMIT", 5),
        getattr(settings, "APPLY_OTP_WINDOW_SECONDS", 3600),
    )


def check_otp_verify_limit(request, application_id: str):
    """Limit OTP verify attempts to ``APPLY_OTP_VERIFY_LIMIT`` per app / hour."""
    application_id = (application_id or "").strip().upper()
    if not application_id:
        return None
    return check_rate_limit(
        request,
        "otp_verify",
        application_id,
        getattr(settings, "APPLY_OTP_VERIFY_LIMIT", 10),
        getattr(settings, "APPLY_OTP_WINDOW_SECONDS", 3600),
    )
