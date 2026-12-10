"""Staged client-IP resolution for login rate limiting, not wired to a route."""

import ipaddress

MAX_FORWARDED_LENGTH = 4096
MAX_FORWARDED_HOPS = 32
IPV4_MAPPED_NETWORK = ipaddress.ip_network("::ffff:0:0/96")


class ClientIPError(ValueError):
    """The client IP or trusted proxy configuration cannot be established."""


def normalize_ip_address(value):
    """Parse a bare IP address, rejecting scoped IPv6 and canonicalizing mapped IPv4."""
    if not isinstance(value, str) or not value:
        raise ValueError("A valid IP address is required.")
    address = ipaddress.ip_address(value)
    if isinstance(address, ipaddress.IPv6Address):
        if address.scope_id:
            raise ValueError("Scoped IPv6 addresses are not supported.")
        if address.ipv4_mapped is not None:
            address = address.ipv4_mapped
    return address


def resolve_login_client_ip(request, *, trusted_proxies):
    """Resolve the nearest untrusted hop using explicitly supplied proxy networks."""
    if not isinstance(trusted_proxies, (list, tuple)):
        raise ClientIPError("Trusted proxies must be a list of IP networks.")
    try:
        networks = []
        for value in trusted_proxies:
            if not isinstance(value, str):
                raise ValueError
            network = ipaddress.ip_network(value, strict=True)
            if isinstance(network, ipaddress.IPv6Network) and (
                network.network_address.scope_id
                or network.subnet_of(IPV4_MAPPED_NETWORK)
            ):
                raise ValueError
            networks.append(network)
        peer = normalize_ip_address(request.META.get("REMOTE_ADDR"))
    except ValueError:
        raise ClientIPError(
            "Invalid client IP or trusted proxy configuration."
        ) from None

    def trusted(address):
        return any(
            address.version == network.version and address in network
            for network in networks
        )

    if not trusted(peer):
        return str(peer)

    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if (
        not isinstance(forwarded, str)
        or not forwarded
        or len(forwarded) > MAX_FORWARDED_LENGTH
    ):
        raise ClientIPError("A valid forwarded client chain is required.")
    hops = forwarded.split(",")
    if len(hops) > MAX_FORWARDED_HOPS:
        raise ClientIPError("The forwarded client chain is too long.")
    try:
        addresses = [normalize_ip_address(hop.strip()) for hop in hops]
    except ValueError:
        raise ClientIPError("A valid forwarded client chain is required.") from None
    for address in reversed(addresses):
        if not trusted(address):
            return str(address)
    raise ClientIPError("The forwarded chain does not identify an untrusted client.")
