"""Client IP resolution for rate limits and audit metadata."""

import logging

from django.conf import settings

from organizations.login_client_ip import ClientIPError, resolve_login_client_ip

logger = logging.getLogger(__name__)


def get_client_ip(request):
    """Resolve the Cloudflare client IP; only use REMOTE_ADDR in debug or tests."""
    try:
        return resolve_login_client_ip(request, allow_local=False)
    except ClientIPError:
        if settings.DEBUG or getattr(settings, "TESTING", False):
            return request.META.get("REMOTE_ADDR") or None

        logger.warning(
            "Unable to resolve client IP; using the shared unresolved rate-limit bucket."
        )
        return None
