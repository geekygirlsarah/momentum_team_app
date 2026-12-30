"""Fail-closed client-IP resolution for login and request rate limiting."""

import ipaddress

from django.conf import settings
from django.http.request import split_domain_port

MAX_CLIENT_IP_HEADER_LENGTH = 64


class ClientIPError(ValueError):
    """The trusted client-IP header is missing or invalid."""


def normalize_ip_address(value):
    """Parse a bare IP address and canonicalize IPv4-mapped IPv6."""
    if not isinstance(value, str) or not value:
        raise ValueError("A valid IP address is required.")
    address = ipaddress.ip_address(value)
    if isinstance(address, ipaddress.IPv6Address):
        if address.scope_id:
            raise ValueError("Scoped IPv6 addresses are not supported.")
        if address.ipv4_mapped is not None:
            address = address.ipv4_mapped
    return address


def resolve_login_client_ip(request, *, allow_local=True):
    """Resolve the trusted client IP, with an explicit local development option."""
    if allow_local and settings.DEBUG and settings.LOCAL_LOGIN_IP_ENABLED:
        host, _ = split_domain_port(request.get_host().lower())
        host = host.rstrip(".")
        if host in {"localhost", "127.0.0.1", "[::1]"} or host.endswith(".localhost"):
            try:
                address = normalize_ip_address(request.META.get("REMOTE_ADDR"))
            except ValueError:
                raise ClientIPError("A valid local client IP is required.") from None
            if not address.is_loopback:
                raise ClientIPError("A local client IP is required.")
            return str(address)

    value = request.META.get("HTTP_CF_CONNECTING_IP")
    if (
        not isinstance(value, str)
        or not value
        or len(value) > MAX_CLIENT_IP_HEADER_LENGTH
    ):
        raise ClientIPError("A valid client-IP header is required.")
    try:
        return str(normalize_ip_address(value))
    except ValueError:
        raise ClientIPError("A valid client-IP header is required.") from None
