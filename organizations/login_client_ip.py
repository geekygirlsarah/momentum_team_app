"""Fail-closed client-IP resolution for staged authentication rate limiting."""

import ipaddress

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


def resolve_login_client_ip(request):
    """Use only Render's Cloudflare-managed client-IP header; never fall back."""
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
